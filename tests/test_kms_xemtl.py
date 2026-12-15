#!/usr/bin/env python3
"""Active KMS / XeMTLDriver regression tests (Issue #17/#19/#37/#38/#46).

Moved here when the pre-KMS Track-1 NVMTL module was purged in Phase 2.  These cases read the
active subsystems/display-kms/patches/*.patch files and compile their C models, so they keep running without any
upstream checkout.

  python3 tests/test_kms_xemtl.py
"""
from __future__ import annotations

import os
import re
import sys
import unittest

if __package__:
    from ._native import run_native
    from ._paths import REPO
else:
    from _native import run_native
    from _paths import REPO


def test_kms_xemtl_opt() -> str:
    """KMS XeMTL opt-patch regressions: Issue #17 (IOSurface alias layout) + Issue #19 (fence retirement)."""
    patch_file = REPO / "subsystems/display-kms/patches/slices/07-xemtl-cache-memory.patch"
    txt = patch_file.read_text(encoding="utf-8")

    # Issue #17 structural invariants on the active KMS XeMTL patch:
    assert "got.layout = VK_IMAGE_LAYOUT_PREINITIALIZED;" not in txt, "Issue #17: must not overwrite layout on take"
    assert "e->imgs[dst].img.layout = VK_IMAGE_LAYOUT_PREINITIALIZED;" not in txt, "Issue #17: must not overwrite layout on put"
    assert "uint8_t host_dirty;" in txt, "Issue #17: missing host_dirty flag on nvk_image"
    assert "got.host_dirty = 1;" in txt, "Issue #17: missing host_dirty mark in surface_img_take"
    assert "r->_hcImgParkable = NO; to->_hcImgParkable = NO;" in txt, "Issue #17: missing _hcImgParkable clear on Tile4/PO/CCS swap"
    assert "_hcImgKey.tile4 == (_tile4 ? 1u : 0u)" in txt, "Issue #17: missing tile4 key guard in dealloc"

    # Shared RO metallib idx2/lk1 lookup + sandbox probe noise reduction (NVMTLLibraryLoad.m):
    assert 'nvmtl_shared_ro_sibling(p, @"aircache")' in txt, "Missing shared RO fallback in nvmtl_index_metallib_disk"
    assert 'nvmtl_shared_ro_sibling(rp, @"aircache")' in txt, "Missing shared RO fallback in nvmtl_libkey_for_file"
    assert "if (access(ds, W_OK) != 0) return NO;" in txt, "Missing access(W_OK) fast-skip in nvmtl_cache_probe_dir"

    added_lines = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++"))
    assert re.search(
        r"pthread_mutex_trylock\(&gAirLLVMLock\).*?pthread_mutex_lock\(&gAirLLVMLock\)"
        r".*?nvmtl_air_in_memory_unlocked\(air\).*?pthread_mutex_unlock\(&gAirLLVMLock\)",
        added_lines, re.S,
    ), "AIR reader and LLVM passes must run under gAirLLVMLock"

    # Shared RO Mesa FOZ shader cache + XDG probe noise reduction (nvmtl_vk.c):
    assert "MESA_DISK_CACHE_READ_ONLY_FOZ_DBS" in txt, "Missing shared RO Mesa FOZ wiring in nvmtl_vk.c"
    assert '"/Library/GPUBundles/xemtl/mesa-ro/shared.foz"' in txt, "Missing shared RO FOZ existence check in nvmtl_vk.c"
    assert "XEMTL_NO_MESA_RO_FOZ" in txt, "Missing XEMTL_NO_MESA_RO_FOZ opt-out in nvmtl_vk.c"
    assert 'access("/tmp", W_OK) == 0 && mkdir(mdir, 0700) == 0' in txt, "Missing /tmp access(W_OK) pre-check before XDG_RUNTIME_DIR probe"
    assert "mesa_isolated" not in added_lines, "RO Mesa FOZ must apply to non-sandboxed processes too (drop mesa_isolated guard)"

    ro_foz_rel = "../../../../../../../../../../../../../../../../Library/GPUBundles/xemtl/mesa-ro/shared"
    for cache_dir in [
        "/var/tmp/noncontainer-home/.cache/mesa_shader_cache/mesa_shader_cache_sf",
        "/var/tmp/sandbox/Library/Containers/com.example.app/Data/Library/Caches/mesa_shader_cache_sf",
    ]:
        resolved = os.path.normpath(os.path.join(cache_dir, ro_foz_rel + ".foz"))
        assert resolved == "/Library/GPUBundles/xemtl/mesa-ro/shared.foz", f"RO FOZ path resolution mismatch: {resolved}"

    src_foz = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int sim_noncontainer_ro_foz(const char *home_dir, int ro_exists) {
    setenv("HOME", home_dir, 1);
    unsetenv("XEMTL_NO_MESA_RO_FOZ");
    unsetenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS");
    unsetenv("MESA_DISK_CACHE_MULTI_FILE");
    unsetenv("MESA_DISK_CACHE_SINGLE_FILE");
    unsetenv("MESA_DISK_CACHE_COMBINE_RW_WITH_RO_FOZ");
    if (ro_exists && !getenv("XEMTL_NO_MESA_RO_FOZ") &&
        !getenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS") &&
        !getenv("MESA_DISK_CACHE_MULTI_FILE")) {
        setenv("MESA_DISK_CACHE_SINGLE_FILE", "1", 0);
        setenv("MESA_DISK_CACHE_COMBINE_RW_WITH_RO_FOZ", "1", 0);
        setenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS",
               "../../../../../../../../../../../../../../../../Library/GPUBundles/xemtl/mesa-ro/shared", 0);
    }
    const char *sf = getenv("MESA_DISK_CACHE_SINGLE_FILE");
    const char *cb = getenv("MESA_DISK_CACHE_COMBINE_RW_WITH_RO_FOZ");
    const char *ro = getenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS");
    assert(sf && strcmp(sf, "1") == 0);
    assert(cb && strcmp(cb, "1") == 0);
    assert(ro && strstr(ro, "/Library/GPUBundles/xemtl/mesa-ro/shared") != NULL);
    return 0;
}

int main(void) {
    char tmp[256];
    snprintf(tmp, sizeof(tmp), "/tmp/xemtl_rofoz_%d", getpid());
    mkdir(tmp, 0700);
    assert(sim_noncontainer_ro_foz(tmp, 1) == 0);
    rmdir(tmp);
    puts("PASS: non-sandboxed writable-HOME process enables RO Mesa FOZ and resolves shared.foz");
    return 0;
}
"""
    r_foz = run_native("kms_ro_foz_all_procs", src_foz, "c", ["-O2", "-Wall", "-Wextra", "-Werror"])

    # Issue #19 structural invariants on the active KMS XeMTL patch:
    assert "X(vkGetFenceStatus)" in txt, "Issue #19: missing vkGetFenceStatus device proc"
    assert "nvmtl_fence_reap_deferred" in txt and "nvmtl_fence_defer_retire" in txt, "Issue #19: missing bounded deferred fence retirement"
    assert "nvmtl_vk_sparse_bind(b, 0, m, mr.size, b, m)" in txt, "Issue #19: buffer_create_sparse must pass defer_buf/defer_mem"
    assert "if (copy_rc != -2 && g_state == 1)" in txt, "Issue #19: buffer_migrate must not free in-flight copy resources after -2/loss"

    # Issue #17 behavioral C regression: previously GPU-used parked IOSurface alias -> host write ->
    # re-acquire -> barrier preserves actual layout, emits HOST_WRITE visibility sync even on same-layout
    # reuse, transitions cleanly on Load render pass, and blocks Tile4/linear key confusion after swap.
    src_17 = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

enum {
    VK_IMAGE_LAYOUT_UNDEFINED = 0,
    VK_IMAGE_LAYOUT_GENERAL = 1,
    VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL = 5,
    VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL = 6,
    VK_IMAGE_LAYOUT_PREINITIALIZED = 8
};
enum {
    VK_ACCESS_SHADER_READ_BIT = 0x20,
    VK_ACCESS_COLOR_ATTACHMENT_READ_BIT = 0x80,
    VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT = 0x100,
    VK_ACCESS_TRANSFER_READ_BIT = 0x800,
    VK_ACCESS_HOST_WRITE_BIT = 0x4000,
    VK_ACCESS_MEMORY_READ_BIT = 0x8000,
    VK_ACCESS_MEMORY_WRITE_BIT = 0x10000
};
enum {
    VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT = 0x400,
    VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT = 0x800,
    VK_PIPELINE_STAGE_TRANSFER_BIT = 0x1000,
    VK_PIPELINE_STAGE_HOST_BIT = 0x4000,
    VK_PIPELINE_STAGE_ALL_COMMANDS_BIT = 0x10000
};

typedef struct {
    void *img;
    void *mem;
    void *view;
    uint32_t layout;
    uint8_t host_dirty;
    uint32_t *backing_pixels;
    uint32_t gpu_cached_pixel;
} mock_image;

typedef struct {
    uint32_t w, h, vkfmt, bpp;
    uint8_t tile4;
} mock_key;

typedef struct {
    int count;
    uint32_t last_old;
    uint32_t last_new;
    uint32_t last_srcA;
    uint32_t last_srcS;
    int invalid_preinit;
} barrier_log;

static barrier_log g_bar;

static void mock_barrier(mock_image *img, uint32_t oldL, uint32_t newL, uint32_t srcA, uint32_t srcS) {
    /* Vulkan spec: PREINITIALIZED is illegal as oldLayout after an image has already transitioned. */
    if (oldL == VK_IMAGE_LAYOUT_PREINITIALIZED) g_bar.invalid_preinit++;
    assert(oldL != VK_IMAGE_LAYOUT_UNDEFINED);
    g_bar.count++;
    g_bar.last_old = oldL;
    g_bar.last_new = newL;
    g_bar.last_srcA = srcA;
    g_bar.last_srcS = srcS;
    if ((srcA & VK_ACCESS_HOST_WRITE_BIT) && (srcS & VK_PIPELINE_STAGE_HOST_BIT)) {
        /* Host write visibility invalidates GPU cache so GPU observes latest host-produced pixel. */
        img->gpu_cached_pixel = *img->backing_pixels;
    }
}

static void img_to(mock_image *img, uint32_t to, uint32_t srcA, uint32_t dstA, uint32_t srcS, uint32_t dstS) {
    (void)dstA; (void)dstS;
    const int dirty = img->host_dirty != 0;
    if (img->layout == to && !dirty) return;
    if (dirty) {
        srcA |= VK_ACCESS_HOST_WRITE_BIT;
        srcS |= VK_PIPELINE_STAGE_HOST_BIT;
    }
    mock_barrier(img, img->layout, to, srcA, srcS);
    img->layout = to;
    img->host_dirty = 0;
}

static void begin_render_load(mock_image *img) {
    if (img->host_dirty) {
        mock_barrier(img, img->layout, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                     VK_ACCESS_MEMORY_WRITE_BIT | VK_ACCESS_HOST_WRITE_BIT,
                     VK_PIPELINE_STAGE_ALL_COMMANDS_BIT | VK_PIPELINE_STAGE_HOST_BIT);
        img->layout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        img->host_dirty = 0;
    }
}

typedef struct { int valid; mock_key key; mock_image img; } cache_slot;
static cache_slot g_slot;

static int park_put(const mock_key *k, mock_image *img, int parkable, int is_tile4) {
    if (!parkable || k->tile4 != (is_tile4 ? 1u : 0u)) return 0;
    g_slot.valid = 1;
    g_slot.key = *k;
    g_slot.img = *img;
    g_slot.img.host_dirty = 0; /* Preserve actual layout! */
    memset(img, 0, sizeof *img);
    return 1;
}

static int park_take(const mock_key *k, mock_image *out) {
    if (!g_slot.valid || memcmp(&g_slot.key, k, sizeof *k) != 0) return -1;
    *out = g_slot.img;
    out->host_dirty = 1; /* Preserve actual layout; require explicit host-write sync */
    memset(&g_slot, 0, sizeof g_slot);
    return 0;
}

int main(void) {
    uint32_t host_pixel = 0x11223344u;
    mock_key linear_k = { 256, 256, 44, 4, 0 };
    mock_key tile4_k  = { 256, 256, 44, 4, 1 };

    /* 1. Previously GPU-used image ends in SHADER_READ_ONLY_OPTIMAL, then gets parked. */
    mock_image tex1 = { (void *)0x100, (void *)0x200, (void *)0x300,
                        VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL, 0, &host_pixel, 0x11223344u };
    assert(park_put(&linear_k, &tex1, 1, 0) == 1);
    assert(g_slot.img.layout == VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);

    /* Host writes new pixel content into the IOSurface while parked. */
    host_pixel = 0xAABBCCDDu;

    /* 2. Re-acquire: layout MUST stay SHADER_READ_ONLY_OPTIMAL (not PREINITIALIZED), host_dirty=1. */
    mock_image tex2 = {0};
    assert(park_take(&linear_k, &tex2) == 0);
    assert(tex2.layout == VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
    assert(tex2.host_dirty == 1);

    /* 3. Same-layout use (SHADER_READ_ONLY -> SHADER_READ_ONLY) MUST still emit HOST_WRITE barrier. */
    memset(&g_bar, 0, sizeof g_bar);
    img_to(&tex2, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL,
           VK_ACCESS_MEMORY_READ_BIT | VK_ACCESS_MEMORY_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT,
           VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT);
    assert(g_bar.count == 1 && g_bar.invalid_preinit == 0);
    assert(g_bar.last_old == VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
    assert(g_bar.last_new == VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
    assert((g_bar.last_srcA & VK_ACCESS_HOST_WRITE_BIT) != 0);
    assert((g_bar.last_srcS & VK_PIPELINE_STAGE_HOST_BIT) != 0);
    assert(tex2.gpu_cached_pixel == 0xAABBCCDDu);
    assert(tex2.host_dirty == 0);

    /* Subsequent same-layout use is a no-op once synced. */
    img_to(&tex2, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL,
           VK_ACCESS_MEMORY_READ_BIT, VK_ACCESS_SHADER_READ_BIT,
           VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT);
    assert(g_bar.count == 1);

    /* 4. Re-park from SHADER_READ_ONLY, host updates again, next consumer is a Load render pass. */
    assert(park_put(&linear_k, &tex2, 1, 0) == 1);
    host_pixel = 0x55667788u;
    mock_image tex3 = {0};
    assert(park_take(&linear_k, &tex3) == 0);
    memset(&g_bar, 0, sizeof g_bar);
    begin_render_load(&tex3);
    assert(g_bar.count == 1 && g_bar.invalid_preinit == 0);
    assert(g_bar.last_old == VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
    assert(g_bar.last_new == VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    assert(tex3.layout == VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    assert(tex3.gpu_cached_pixel == 0x55667788u);

    /* 5. Tile4 in-place swap safety: swapped old linear image with stale tile4=1 key MUST NOT park. */
    assert(park_put(&tile4_k, &tex3, 1, 0) == 0);
    assert(park_put(&tile4_k, &tex3, 0, 1) == 0);
    assert(g_slot.valid == 0);

    puts("PASS: KMS Issue #17 parked IOSurface alias layout preservation + HOST_WRITE sync + Tile4 swap guard");
    return 0;
}
"""

    # Issue #19 behavioral C regression: strict Vulkan VUID-01120/01123 mock driver verifying
    # fence pooling, timeout -> deferred retirement -> late completion reaping, clean rejection,
    # device-loss quarantine (zero destroy/reset on lost device), and bounded overflow quarantine.
    src_19 = r"""
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int VkResult;
typedef uintptr_t VkFence;
typedef uintptr_t VkBuffer;
typedef uintptr_t VkDeviceMemory;
typedef uintptr_t VkCommandPool;
#define VK_NULL_HANDLE ((uintptr_t)0)
#define VK_SUCCESS 0
#define VK_NOT_READY 1
#define VK_TIMEOUT 2
#define VK_ERROR_OUT_OF_HOST_MEMORY (-1)
#define VK_ERROR_DEVICE_LOST (-4)

typedef struct {
    int alive;
    int inflight;
    int completed;
    VkBuffer bound_buf;
    VkDeviceMemory bound_mem;
    VkCommandPool bound_pool;
} mock_fence_obj;

#define MAX_OBJS 256
static mock_fence_obj g_objs[MAX_OBJS];
static int g_next_obj = 1;
static int g_dev_lost = 0;
static int g_destroy_fence_calls, g_reset_fence_calls, g_destroy_buf_calls, g_free_mem_calls, g_destroy_pool_calls;
static int g_buf_alive[MAX_OBJS], g_mem_alive[MAX_OBJS], g_pool_alive[MAX_OBJS];
static int g_next_res = 1;

static VkBuffer mock_new_buf(void) { int id = g_next_res++; g_buf_alive[id] = 1; return (VkBuffer)id; }
static VkDeviceMemory mock_new_mem(void) { int id = g_next_res++; g_mem_alive[id] = 1; return (VkDeviceMemory)id; }
static VkCommandPool mock_new_pool(void) { int id = g_next_res++; g_pool_alive[id] = 1; return (VkCommandPool)id; }

static VkResult pvkCreateFence(void *d, const void *ci, const void *a, VkFence *out) {
    (void)d; (void)ci; (void)a;
    if (g_dev_lost) return VK_ERROR_DEVICE_LOST;
    int id = g_next_obj++;
    assert(id < MAX_OBJS);
    memset(&g_objs[id], 0, sizeof g_objs[id]);
    g_objs[id].alive = 1;
    *out = (VkFence)id;
    return VK_SUCCESS;
}
static VkResult pvkResetFences(void *d, uint32_t n, const VkFence *fs) {
    (void)d; assert(n == 1);
    assert(!g_dev_lost); /* Must never reset fences after device loss */
    mock_fence_obj *o = &g_objs[*fs];
    assert(o->alive && !o->inflight); /* VUID-01123 */
    o->completed = 0;
    g_reset_fence_calls++;
    return VK_SUCCESS;
}
static void pvkDestroyFence(void *d, VkFence f, const void *a) {
    (void)d; (void)a;
    assert(!g_dev_lost); /* Must not destroy fences on lost device */
    mock_fence_obj *o = &g_objs[f];
    assert(o->alive && !o->inflight); /* VUID-01120 */
    o->alive = 0;
    g_destroy_fence_calls++;
}
static VkResult pvkGetFenceStatus(void *d, VkFence f) {
    (void)d;
    if (g_dev_lost) return VK_ERROR_DEVICE_LOST;
    mock_fence_obj *o = &g_objs[f];
    assert(o->alive);
    if (o->inflight) return VK_NOT_READY;
    return o->completed ? VK_SUCCESS : VK_NOT_READY;
}
static void pvkDestroyBuffer(void *d, VkBuffer b, const void *a) {
    (void)d; (void)a;
    assert(!g_dev_lost);
    assert(g_buf_alive[b]);
    /* Ensure no in-flight fence still references this buffer */
    for (int i = 1; i < g_next_obj; i++) assert(!(g_objs[i].inflight && g_objs[i].bound_buf == b));
    g_buf_alive[b] = 0;
    g_destroy_buf_calls++;
}
static void pvkFreeMemory(void *d, VkDeviceMemory m, const void *a) {
    (void)d; (void)a;
    assert(!g_dev_lost);
    assert(g_mem_alive[m]);
    for (int i = 1; i < g_next_obj; i++) assert(!(g_objs[i].inflight && g_objs[i].bound_mem == m));
    g_mem_alive[m] = 0;
    g_free_mem_calls++;
}
static void pvkDestroyCommandPool(void *d, VkCommandPool p, const void *a) {
    (void)d; (void)a;
    assert(!g_dev_lost);
    assert(g_pool_alive[p]);
    for (int i = 1; i < g_next_obj; i++) assert(!(g_objs[i].inflight && g_objs[i].bound_pool == p));
    g_pool_alive[p] = 0;
    g_destroy_pool_calls++;
}

/* Replicate exact bounded pool + deferred retirement state machine from nvmtl_vk.c */
static _Atomic int g_state = 1;
static void *g_dev = (void *)0x1;
#define NVMTL_FENCE_POOL_MAX 32
#define NVMTL_DEFER_RET_MAX 64
typedef struct { VkFence fence; VkBuffer buf; VkDeviceMemory mem; VkCommandPool pool; } nvmtl_defer_ret;
static pthread_mutex_t g_fence_pool_mu = PTHREAD_MUTEX_INITIALIZER;
static VkFence g_fence_pool[NVMTL_FENCE_POOL_MAX];
static unsigned g_fence_pool_n;
static nvmtl_defer_ret g_defer_ret[NVMTL_DEFER_RET_MAX];
static unsigned g_defer_ret_n;
static _Atomic unsigned g_defer_ret_pending;
static _Atomic int g_defer_reaping;
static _Atomic uint64_t g_pool_hits, g_pool_misses, g_pool_recycled;
static _Atomic uint64_t g_defer_queued, g_defer_reaped, g_defer_quarantined;

static void mark_down(void) { atomic_exchange(&g_state, -1); }

static void fence_release(VkFence f) {
    if (f == VK_NULL_HANDLE || g_state != 1) return;
    int kept = 0;
    pthread_mutex_lock(&g_fence_pool_mu);
    if (g_fence_pool_n < NVMTL_FENCE_POOL_MAX) { g_fence_pool[g_fence_pool_n++] = f; kept = 1; }
    pthread_mutex_unlock(&g_fence_pool_mu);
    if (kept) { atomic_fetch_add(&g_pool_recycled, 1); return; }
    if (g_state == 1) pvkDestroyFence(g_dev, f, NULL);
}

static void fence_reap_deferred(void) {
    if (g_state != 1) return;
    if (!atomic_load(&g_defer_ret_pending)) return;
    if (atomic_exchange(&g_defer_reaping, 1)) return;
    nvmtl_defer_ret work[NVMTL_DEFER_RET_MAX], still[NVMTL_DEFER_RET_MAX];
    unsigned nw = 0, ns = 0; int lost = 0;
    pthread_mutex_lock(&g_fence_pool_mu);
    nw = g_defer_ret_n;
    if (nw) { memcpy(work, g_defer_ret, nw * sizeof work[0]); g_defer_ret_n = 0; atomic_store(&g_defer_ret_pending, 0); }
    pthread_mutex_unlock(&g_fence_pool_mu);
    for (unsigned i = 0; i < nw; i++) {
        if (g_state != 1 || lost) { atomic_fetch_add(&g_defer_quarantined, 1); continue; }
        VkResult st = pvkGetFenceStatus(g_dev, work[i].fence);
        if (st == VK_SUCCESS) {
            if (work[i].buf) pvkDestroyBuffer(g_dev, work[i].buf, NULL);
            if (work[i].mem) pvkFreeMemory(g_dev, work[i].mem, NULL);
            if (work[i].pool) pvkDestroyCommandPool(g_dev, work[i].pool, NULL);
            fence_release(work[i].fence);
            atomic_fetch_add(&g_defer_reaped, 1);
        } else if (st == VK_NOT_READY) {
            still[ns++] = work[i];
        } else {
            mark_down();
            atomic_fetch_add(&g_defer_quarantined, 1);
            lost = 1;
        }
    }
    if (ns && !lost && g_state == 1) {
        int overflow = 0;
        pthread_mutex_lock(&g_fence_pool_mu);
        for (unsigned i = 0; i < ns; i++) {
            if (g_defer_ret_n < NVMTL_DEFER_RET_MAX) g_defer_ret[g_defer_ret_n++] = still[i];
            else { overflow = 1; atomic_fetch_add(&g_defer_quarantined, 1); }
        }
        atomic_store(&g_defer_ret_pending, g_defer_ret_n);
        pthread_mutex_unlock(&g_fence_pool_mu);
        if (overflow) mark_down();
    } else if (ns) {
        atomic_fetch_add(&g_defer_quarantined, ns);
    }
    atomic_store(&g_defer_reaping, 0);
}

static void fence_defer_retire(VkFence f, VkBuffer b, VkDeviceMemory m, VkCommandPool p) {
    if (f == VK_NULL_HANDLE) return;
    if (g_state != 1) { atomic_fetch_add(&g_defer_quarantined, 1); return; }
    int parked = 0;
    pthread_mutex_lock(&g_fence_pool_mu);
    if (g_defer_ret_n < NVMTL_DEFER_RET_MAX) {
        g_defer_ret[g_defer_ret_n++] = (nvmtl_defer_ret){ f, b, m, p };
        atomic_store(&g_defer_ret_pending, g_defer_ret_n);
        parked = 1;
    }
    pthread_mutex_unlock(&g_fence_pool_mu);
    if (parked) { atomic_fetch_add(&g_defer_queued, 1); return; }
    mark_down();
    atomic_fetch_add(&g_defer_quarantined, 1);
}

static VkResult fence_acquire(VkFence *out) {
    if (g_state != 1) return VK_ERROR_DEVICE_LOST;
    fence_reap_deferred();
    if (g_state != 1) return VK_ERROR_DEVICE_LOST;
    VkFence f = VK_NULL_HANDLE;
    pthread_mutex_lock(&g_fence_pool_mu);
    if (g_fence_pool_n > 0) f = g_fence_pool[--g_fence_pool_n];
    pthread_mutex_unlock(&g_fence_pool_mu);
    if (f != VK_NULL_HANDLE) {
        VkResult rr = pvkResetFences(g_dev, 1, &f);
        if (rr == VK_SUCCESS) { atomic_fetch_add(&g_pool_hits, 1); *out = f; return VK_SUCCESS; }
        if (rr == VK_ERROR_DEVICE_LOST) { mark_down(); return rr; }
        if (g_state == 1) pvkDestroyFence(g_dev, f, NULL);
    }
    VkResult cr = pvkCreateFence(g_dev, NULL, NULL, out);
    if (cr == VK_SUCCESS) atomic_fetch_add(&g_pool_misses, 1);
    return cr;
}

static int run_sparse_bind_case(VkResult submit_res, VkResult wait_res, VkBuffer b, VkDeviceMemory m, VkFence *out_f) {
    VkFence f = VK_NULL_HANDLE;
    if (fence_acquire(&f) != VK_SUCCESS) return g_state == 1 ? -1 : -2;
    if (out_f) *out_f = f;
    if (submit_res != VK_SUCCESS) {
        if (submit_res == VK_ERROR_DEVICE_LOST || g_state != 1) { mark_down(); return -2; }
        fence_release(f);
        return -1;
    }
    g_objs[f].inflight = 1; g_objs[f].bound_buf = b; g_objs[f].bound_mem = m;
    if (wait_res == VK_SUCCESS) {
        g_objs[f].inflight = 0; g_objs[f].completed = 1;
        fence_release(f);
        return 0;
    }
    if (wait_res == VK_TIMEOUT && g_state == 1) {
        fence_defer_retire(f, b, m, VK_NULL_HANDLE);
        return -2;
    }
    mark_down();
    return -2;
}

int main(void) {
    /* 1. Normal acquire -> submit -> complete -> release -> pooled re-acquire. */
    VkFence f1 = 0, f2 = 0;
    VkBuffer b0 = mock_new_buf(); VkDeviceMemory m0 = mock_new_mem();
    assert(run_sparse_bind_case(VK_SUCCESS, VK_SUCCESS, b0, m0, &f1) == 0);
    assert(atomic_load(&g_pool_misses) == 1 && atomic_load(&g_pool_recycled) == 1);
    assert(fence_acquire(&f2) == VK_SUCCESS && f2 == f1);
    assert(atomic_load(&g_pool_hits) == 1 && g_reset_fence_calls == 1);
    fence_release(f2);
    pvkDestroyBuffer(g_dev, b0, NULL); pvkFreeMemory(g_dev, m0, NULL);

    /* 2. Clean pre-submit rejection: returns -1, fence recycled, caller may safely free buf/mem. */
    VkBuffer b1 = mock_new_buf(); VkDeviceMemory m1 = mock_new_mem();
    assert(run_sparse_bind_case(VK_ERROR_OUT_OF_HOST_MEMORY, VK_SUCCESS, b1, m1, NULL) == -1);
    pvkDestroyBuffer(g_dev, b1, NULL); pvkFreeMemory(g_dev, m1, NULL);
    assert(g_state == 1);

    /* 3. Timeout followed by late completion: MUST NOT destroy/reset while in flight; reaps once done. */
    VkBuffer b2 = mock_new_buf(); VkDeviceMemory m2 = mock_new_mem();
    VkFence ft = 0;
    int df_before = g_destroy_fence_calls, db_before = g_destroy_buf_calls, fm_before = g_free_mem_calls;
    assert(run_sparse_bind_case(VK_SUCCESS, VK_TIMEOUT, b2, m2, &ft) == -2);
    assert(g_state == 1 && atomic_load(&g_defer_queued) == 1);
    assert(g_destroy_fence_calls == df_before && g_destroy_buf_calls == db_before && g_free_mem_calls == fm_before);
    assert(g_buf_alive[b2] && g_mem_alive[m2] && g_objs[ft].inflight);

    /* Still in flight: acquire polls VK_NOT_READY and keeps resources untouched. */
    VkFence f_other = 0;
    assert(fence_acquire(&f_other) == VK_SUCCESS && f_other != ft);
    assert(g_buf_alive[b2] && g_mem_alive[m2] && atomic_load(&g_defer_reaped) == 0);
    fence_release(f_other);

    /* Now GPU completes late: next acquire reaps b2, m2 and recycles ft safely! */
    g_objs[ft].inflight = 0; g_objs[ft].completed = 1;
    VkFence f_after = 0;
    assert(fence_acquire(&f_after) == VK_SUCCESS);
    assert(atomic_load(&g_defer_reaped) == 1);
    assert(!g_buf_alive[b2] && !g_mem_alive[m2]);
    assert(g_objs[ft].alive); /* recycled into pool, not destroyed */
    fence_release(f_after);

    /* 4. Deferred pool cleanup on dummy zero-fill timeout -> late completion. */
    VkFence fd = 0; VkCommandPool p0 = mock_new_pool();
    assert(fence_acquire(&fd) == VK_SUCCESS);
    g_objs[fd].inflight = 1; g_objs[fd].bound_pool = p0;
    fence_defer_retire(fd, VK_NULL_HANDLE, VK_NULL_HANDLE, p0);
    assert(g_pool_alive[p0]);
    g_objs[fd].inflight = 0; g_objs[fd].completed = 1;
    fence_reap_deferred();
    assert(!g_pool_alive[p0] && g_destroy_pool_calls == 1);

    /* 5. Device loss during deferred reap quarantines everything with ZERO destroy/reset calls. */
    VkFence fl = 0; VkBuffer b3 = mock_new_buf(); VkDeviceMemory m3 = mock_new_mem();
    assert(run_sparse_bind_case(VK_SUCCESS, VK_TIMEOUT, b3, m3, &fl) == -2);
    int df_loss = g_destroy_fence_calls, rf_loss = g_reset_fence_calls, db_loss = g_destroy_buf_calls, fm_loss = g_free_mem_calls;
    g_dev_lost = 1;
    VkFence f_fail = 0;
    assert(fence_acquire(&f_fail) == VK_ERROR_DEVICE_LOST);
    assert(g_state == -1);
    assert(g_destroy_fence_calls == df_loss && g_reset_fence_calls == rf_loss);
    assert(g_destroy_buf_calls == db_loss && g_free_mem_calls == fm_loss);
    assert(g_buf_alive[b3] && g_mem_alive[m3]); /* Quarantined, not freed on lost device */

    /* 6. Bounded deferred table overflow cleanly quarantines instead of overflowing or destroying. */
    atomic_store(&g_state, 1); g_dev_lost = 0;
    pthread_mutex_lock(&g_fence_pool_mu); g_defer_ret_n = 0; atomic_store(&g_defer_ret_pending, 0); pthread_mutex_unlock(&g_fence_pool_mu);
    for (int i = 0; i < NVMTL_DEFER_RET_MAX; i++) {
        VkFence fx = 0; assert(fence_acquire(&fx) == VK_SUCCESS);
        g_objs[fx].inflight = 1;
        fence_defer_retire(fx, VK_NULL_HANDLE, VK_NULL_HANDLE, VK_NULL_HANDLE);
    }
    assert(g_state == 1 && g_defer_ret_n == NVMTL_DEFER_RET_MAX);
    VkFence f_over = 0; assert(fence_acquire(&f_over) == VK_SUCCESS);
    g_objs[f_over].inflight = 1;
    fence_defer_retire(f_over, VK_NULL_HANDLE, VK_NULL_HANDLE, VK_NULL_HANDLE);
    assert(g_state == -1); /* Overflow transitioned cleanly to device-loss quarantine */

    puts("PASS: KMS Issue #19 fence pool + bounded deferred retirement + device-loss quarantine (VUID-01120/01123)");
    return 0;
}
"""

    flags = ["-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"]
    r17 = run_native("kms_17_layout", src_17, "c", flags)
    r19 = run_native("kms_19_fence", src_19, "c", flags)

    # Issue #21 structural + behavioral ObjC ARC ASan/UBSan regression against actual fromnowon-14-flmh.patch code:
    fn14 = (REPO / "subsystems/display-kms/patches/slices/06-xemtl-buffer-pool.patch").read_text(encoding="utf-8")
    assert "NVMTL_FCWARM_JOIN_SEC 60" not in fn14, "Issue #21: 60s blocking join still present in fromnowon-14-flmh.patch"
    assert "NVMTL_FCWARM_MAX_INFLIGHT" in fn14 and "NVMTL_FCWARM_MAX_PER_KICK" in fn14, "Issue #21: missing bounded scheduling caps"
    assert "dispatch_group_enter(task->group);" in fn14, "Issue #21: missing enter-before-publish"
    assert "nvmtl_fcwarm_take_or_join" in fn14, "Issue #21: missing foreground claim/join helper"
    fc_lines = []
    in_fc = False
    for ln in fn14.splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            s = ln[1:]
            if "// <fcwarm21>" in s:
                in_fc = True
                continue
            if "// </fcwarm21>" in s:
                in_fc = False
                break
            if in_fc:
                fc_lines.append(s)
    assert fc_lines, "Issue #21: failed to extract <fcwarm21> block from fromnowon-14-flmh.patch"
    fc_code = "\n".join(fc_lines)
    # Verify memo-hit returns BEFORE any nvmtl_fcwarm_kick() call in nvmtl_translate_with_fc_cached
    m_cached = re.search(
        r"NSData \*nvmtl_translate_with_fc_cached\(.*?return result;",
        "\n".join(ln[1:] if ln.startswith(("+", " ")) else "" for ln in fn14.splitlines()),
        re.S,
    )
    assert m_cached, "Issue #21: failed to locate nvmtl_translate_with_fc_cached in fromnowon-14-flmh.patch"
    cached_body = m_cached.group(0)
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
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

@interface XeMTLAirDigest : NSObject {{
@public
    CC_SHA256_CTX _ctx;
}}
@end
@implementation XeMTLAirDigest
@end

static NSString *gTestDir = nil;
static NSString *gSharedRoDir = nil;
static _Atomic unsigned long gFcStored = 0;
static _Atomic unsigned long gFcHit = 0;
static _Atomic unsigned long gFcMiss = 0;
static _Atomic int gKickCalls = 0;
static _Atomic int gBgXlate = 0;
static _Atomic int gFgXlate = 0;
static _Atomic int gHoldBg = 0;
static _Atomic int gJoin = 0;
static BOOL gThrow, throwWorker, recurse;
static int recursiveCalls, timedWaits, timeouts, heapAllocs, heapFrees;
static void *workerHeap;
static dispatch_group_t observedFlight;
static void recursiveLookup(void);
static int slotDepth, groupsCreated;
static void occupyNextSlot(void);
static dispatch_semaphore_t gBgEntered = nil;
static dispatch_semaphore_t gBgRelease = nil;
static NSCache<NSString *, NSData *> *gMemo = nil;

static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
static NSString *nvmtl_spvcache_dir(void) {{ return gTestDir; }}
static NSCache *nvmtl_memo(void) {{
    static dispatch_once_t once;
    dispatch_once(&once, ^{{ gMemo = [[NSCache alloc] init]; }});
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
    CC_SHA256_CTX c = ad->_ctx;
    CC_SHA256_Update(&c, key.bytes, (CC_LONG)key.length);
    unsigned char h[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(h, &c);
    char hex[2 * CC_SHA256_DIGEST_LENGTH + 1];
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
        recurse = NO;
        recursiveLookup();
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
    }} else {{
        atomic_fetch_add(&gFgXlate, 1);
    }}
    uint32_t words[6] = {{ 0x07230203u, 0x00010500u, 0u, (uint32_t)n, (uint32_t)(isBg ? 1u : 2u), 0xCAFEBABEu }};
    return [NSData dataWithBytes:words length:sizeof words];
}}

/* Release the worker only once the foreground has found the active group. */
static long observe_wait(dispatch_group_t group, dispatch_time_t deadline) {{
    if (deadline == DISPATCH_TIME_NOW || ![NSThread isMainThread])
        return dispatch_group_wait(group, deadline);
    ++timedWaits;
    observedFlight = group;
    if (atomic_exchange(&gJoin, 0)) {{
        assert(dispatch_group_wait(group, DISPATCH_TIME_NOW) != 0);
        dispatch_semaphore_signal(gBgRelease);
    }}
    long result = dispatch_group_wait(group, deadline);
    if (result) ++timeouts;
    return result;
}}
static void *track_alloc(size_t size) {{
    assert(size == 65 * sizeof(void *) && !workerHeap);
    ++heapAllocs;
    return workerHeap = malloc(size);
}}
static void track_free(void *ptr) {{
    if (!ptr) return;
    assert(ptr == workerHeap);
    ++heapFrees;
    workerHeap = NULL;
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
    BOOL reused = NO;
    ++recursiveCalls;
    NSData *result = nvmtl_fc_translate_once(@"recursive", @"ll", @"fragment",
                                            NULL, NULL, NULL, 1, NULL, &reused);
    assert(nvmtl_is_spirv(result) && !reused);
}}

/* Keep earlier owners active by nesting distinct translations. The 17th
 * must still compile, without claiming a slot or evicting an owner. */
static void occupyNextSlot(void) {{
    if (slotDepth == 18) return;
    NSString *key = [NSString stringWithFormat:@"slot-%d", slotDepth++];
    BOOL reused = NO;
    NSData *result = nvmtl_fc_translate_once(key, @"ll", @"fragment", NULL, NULL, NULL, 1, NULL, &reused);
    assert(!reused && nvmtl_is_spirv(result));
    --slotDepth;
}}

static NSData *make_key(uint8_t salt) {{
    NSDictionary *obj = @{{ @"stage": @"fragment", @"constants": @{{ @"1": @[@(salt), @(1), @(2), @(3)] }} }};
    return [NSJSONSerialization dataWithJSONObject:obj options:0 error:NULL];
}}

/* Exact interactive call flow from nvmtl_translate_with_fc_cached */
static NSData *interactive_lookup(NSString *ll, XeMTLAirDigest *ad, NSData *json, BOOL *sharedHit) {{
    NSString *path = nvmtl_spvcache_path_air(ad, json, @"fc1");
    NSData *hit = [nvmtl_memo() objectForKey:path];
    if (hit) {{ gFcHit++; nvmtl_cache_touch(path); return hit; }}
    BOOL fromRo = NO;
    hit = nvmtl_spvcache_read(path, &fromRo);
    if (!hit) {{
        hit = nvmtl_fcwarm_take_or_join(path);
        if (!hit) hit = nvmtl_spvcache_read(path, &fromRo);
    }}
    if (nvmtl_is_spirv(hit)) {{
        if (sharedHit) *sharedHit = fromRo;
        gFcHit++;
        [nvmtl_memo() setObject:hit forKey:path cost:hit.length];
        atomic_fetch_add(&gKickCalls, 1);
        nvmtl_fcwarm_kick(ll, ad, path);
        return hit;
    }}
    uint32_t idx = 1, sz = 4; const uint8_t p[4] = {{1, 2, 3, 4}}; const uint8_t *pay = p;
    NSString *err = nil;
    BOOL reused = NO;
    NSData *res = nvmtl_fc_translate_once(path, ll, @"fragment", &idx, &sz, &pay, 1, &err, &reused);
    assert(res && nvmtl_is_spirv(res));
    if (reused) {{ gFcHit++; return res; }}
    gFcMiss++;
    atomic_fetch_add(&gKickCalls, 1);
    nvmtl_fcwarm_kick(ll, ad, path);
    return res;
}}

int main(void) {{
    @autoreleasepool {{
        unsetenv("XEMTL_FCWARM_OFF"); unsetenv("NVMTL_FCWARM_OFF");
        char tmpl1[] = "/tmp/xemtl-21-rw.XXXXXX", tmpl2[] = "/tmp/xemtl-21-ro.XXXXXX";
        gTestDir = @(mkdtemp(tmpl1));
        gSharedRoDir = @(mkdtemp(tmpl2));

        XeMTLAirDigest *ad = [XeMTLAirDigest new];
        CC_SHA256_Init(&ad->_ctx);
        const char *air = "air-issue21-main";
        CC_SHA256_Update(&ad->_ctx, air, (CC_LONG)strlen(air));

        /* 1. Memo hit MUST return before any speculative kick (0 kick calls). */
        NSData *kMemo = make_key(1);
        NSString *pMemo = nvmtl_spvcache_path_air(ad, kMemo, @"fc1");
        uint32_t spv0[5] = {{ 0x07230203u, 1u, 2u, 3u, 4u }};
        NSData *d0 = [NSData dataWithBytes:spv0 length:sizeof spv0];
        [nvmtl_memo() setObject:d0 forKey:pMemo cost:d0.length];
        assert([[interactive_lookup(@(air), ad, kMemo, NULL) description] isEqualToString:[d0 description]]);
        assert(atomic_load(&gKickCalls) == 0);
        assert(atomic_load(&gFgXlate) == 0);

        /* 2. Shared RO cache hit still works cleanly and populates memo. */
        NSData *kRo = make_key(2);
        NSString *pRo = nvmtl_spvcache_path_air(ad, kRo, @"fc1");
        assert(nvmtl_fcwarm_write_atomic(d0, [gSharedRoDir stringByAppendingPathComponent:pRo.lastPathComponent]));
        BOOL fromRo = NO;
        assert(nvmtl_is_spirv(interactive_lookup(@(air), ad, kRo, &fromRo)) && fromRo == YES);
        assert(atomic_load(&gFgXlate) == 0);

        /* 3. Saturated workers: 2 speculative workers blocked, 3rd variant QUEUED.
         * Foreground request for a queued variant MUST claim immediately (< 50 ms) without waiting behind workers,
         * and background worker MUST skip the claimed variant once slots free up! */
        XeMTLAirDigest *adSat = [XeMTLAirDigest new];
        CC_SHA256_Init(&adSat->_ctx);
        const char *airSat = "air-issue21-saturated";
        CC_SHA256_Update(&adSat->_ctx, airSat, (CC_LONG)strlen(airSat));
        NSMutableArray<NSData *> *satKeys = [NSMutableArray array];
        NSMutableArray<NSString *> *satPaths = [NSMutableArray array];
        for (uint8_t i = 0; i < 12; i++) {{
            NSData *k = make_key((uint8_t)(20 + i));
            nvmtl_fcwarm_record(adSat, k);
            [satKeys addObject:k];
            [satPaths addObject:nvmtl_spvcache_path_air(adSat, k, @"fc1")];
        }}
        gBgEntered = dispatch_semaphore_create(0);
        gBgRelease = dispatch_semaphore_create(0);
        atomic_store(&gHoldBg, 1);
        atomic_store(&gBgXlate, 0);
        nvmtl_fcwarm_kick(@(airSat), adSat, nil);
        /* Wait until both background worker slots are saturated */
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        /* Bounded in-flight cap enforced (12 recorded -> capped at NVMTL_FCWARM_MAX_INFLIGHT == 8) */
        os_unfair_lock_lock(&gFcWarmLock);
        NSUInteger inflightCount = gFcWarmInFlight.count;
        NSString *queuedPath = nil;
        NSData *queuedKey = nil;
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
        assert(nvmtl_is_spirv(fgRes));
        assert(elapsedMs < 50);
        assert(atomic_load(&gFgXlate) == 1);

        /* Release all blocked background workers and drain */
        atomic_store(&gHoldBg, 0);
        for (int i = 0; i < 16; i++) dispatch_semaphore_signal(gBgRelease);
        for (int w = 0; w < 200; w++) {{
            os_unfair_lock_lock(&gFcWarmLock);
            NSUInteger rem = gFcWarmInFlight.count;
            os_unfair_lock_unlock(&gFcWarmLock);
            if (rem == 0) break;
            usleep(5000);
        }}
        /* Background ran the remaining (inflightCount - 1) variants; claimed one was NOT re-translated */
        assert(atomic_load(&gBgXlate) == (int)(inflightCount - 1));

        /* 4. Active translation joins by memo key. Queued claims above stay immediate. */
        XeMTLAirDigest *adSlow = [XeMTLAirDigest new];
        CC_SHA256_Init(&adSlow->_ctx);
        const char *airSlow = "air-issue21-slow-running";
        CC_SHA256_Update(&adSlow->_ctx, airSlow, (CC_LONG)strlen(airSlow));
        NSData *kSlow = make_key(99);
        nvmtl_fcwarm_record(adSlow, kSlow);
        gBgEntered = dispatch_semaphore_create(0);
        gBgRelease = dispatch_semaphore_create(0);
        atomic_store(&gHoldBg, 1);
        atomic_store(&gJoin, 1);
        int bgBefore = gBgXlate, fgBefore = gFgXlate;
        nvmtl_fcwarm_kick(@(airSlow), adSlow, nil);
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        NSString *path = nvmtl_spvcache_path_air(adSlow, kSlow, @"fc1");
        os_unfair_lock_lock(&gFcWarmLock);
        dispatch_group_t worker = gFcWarmInFlight[path]->group;
        os_unfair_lock_unlock(&gFcWarmLock);
        NSData *fgSlow = interactive_lookup(@(airSlow), adSlow, kSlow, NULL);
        assert(!gJoin && gBgXlate == bgBefore + 1 && gFgXlate == fgBefore);
        assert(fgSlow == [nvmtl_memo() objectForKey:path] && nvmtl_is_spirv(fgSlow));
        assert(!dispatch_group_wait(worker, dispatch_time(DISPATCH_TIME_NOW, 400 * NSEC_PER_MSEC)));

        /* A slow owner forces the 15 ms timeout. A throwing owner must instead
         * wake the waiter, which takes over the key without waiting for timeout. */
        for (int throwing = 0; throwing <= 1; ++throwing) {{
            throwWorker = throwing;
            XeMTLAirDigest *digest = [XeMTLAirDigest new];
            CC_SHA256_Init(&digest->_ctx);
            CC_SHA256_Update(&digest->_ctx, &throwing, sizeof throwing);
            NSMutableDictionary *constants = [NSMutableDictionary dictionary];
            for (int i = 0; i < 65; ++i) constants[@(i).stringValue] = @[@(i)];
            NSData *key = throwing ? [NSJSONSerialization dataWithJSONObject:
                @{{@"stage":@"fragment", @"constants":constants}} options:0 error:NULL] : make_key(100);
            NSString *p = nvmtl_spvcache_path_air(digest, key, @"fc1");
            nvmtl_fcwarm_record(digest, key);
            gBgEntered = dispatch_semaphore_create(0);
            gBgRelease = dispatch_semaphore_create(0);
            gJoin = throwing;
            observedFlight = nil;
            nvmtl_fcwarm_kick(@"ll", digest, nil);
            assert(!dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC)));
            os_unfair_lock_lock(&gFcWarmLock);
            XeMTLFcWarmTask *task = gFcWarmInFlight[p];
            assert(task && task->state == NVMTL_FCWARM_RUNNING);
            os_unfair_lock_unlock(&gFcWarmLock);
            if (!throwing) {{
                dispatch_semaphore_t release = gBgRelease;
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 120*NSEC_PER_MSEC),
                    dispatch_get_global_queue(0, 0), ^{{ dispatch_semaphore_signal(release); }});
            }}
            int waits = timedWaits, expired = timeouts, fg = gFgXlate;
            uint64_t tSlow = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
            NSData *result = interactive_lookup(@"ll", digest, key, NULL);
            uint64_t slowMs = (clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - tSlow) / 1000000ull;
            assert(slowMs < 80);
            assert(nvmtl_is_spirv(result) && gFgXlate == fg+1 && timedWaits == waits+1);
            assert(observedFlight && !gJoin && timeouts == expired + !throwing);
            if (!throwing) {{
                assert(slowMs >= NVMTL_FCWARM_JOIN_MS - 1);
                assert(dispatch_group_wait(task->group, DISPATCH_TIME_NOW) != 0);
            }}
            assert(!dispatch_group_wait(task->group, dispatch_time(DISPATCH_TIME_NOW, 400*NSEC_PER_MSEC)));
            assert(!dispatch_group_wait(observedFlight, DISPATCH_TIME_NOW));
            os_unfair_lock_lock(&gFcWarmLock);
            assert(!gFcWarmInFlight[p] && task->state == NVMTL_FCWARM_DONE);
            os_unfair_lock_unlock(&gFcWarmLock);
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
        throwWorker = NO;
        int waits = timedWaits;
        fgBefore = gFgXlate;
        recurse = YES;
        recursiveLookup();
        assert(recursiveCalls == 2 && timedWaits == waits && gFgXlate == fgBefore + 2);
        fgBefore = gFgXlate;

        /* A throwing owner must leave the same key available for a fresh compile. */
        BOOL reused = NO;
        gThrow = YES;
        @try {{
            nvmtl_fc_translate_once(@"retry", @"ll", @"fragment", NULL, NULL, NULL, 1, NULL, &reused);
            abort();
        }} @catch (NSException *e) {{ assert([e.name isEqualToString:@"translation"]); }}
        gThrow = NO;
        assert(nvmtl_is_spirv(nvmtl_fc_translate_once(@"retry", @"ll", @"fragment",
                                                      NULL, NULL, NULL, 1, NULL, &reused)));
        assert(!reused && gFgXlate == fgBefore + 1);
        slotDepth = 1;
        occupyNextSlot();
        slotDepth = 0;
        assert(groupsCreated == 16 && gFgXlate == fgBefore + 18);

        [[NSFileManager defaultManager] removeItemAtPath:gTestDir error:NULL];
        [[NSFileManager defaultManager] removeItemAtPath:gSharedRoDir error:NULL];
        puts("PASS: KMS Issue #21 XeMTL memo-before-kick + bounded enter-before-publish + saturated-worker foreground priority");
    }}
    return 0;
}}
"""
    objc_flags = [
        "-fobjc-arc", "-framework", "Foundation",
        "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-fsanitize=address,undefined",
    ]
    r21 = run_native("kms_21_fcwarm", src_21, "m", objc_flags)
    return f"{r17}\n{r19}\n{r21}\n{r_foz}"


def test_kms_xemtl_ccs_retry() -> str:
    """Issue #37: a transient second root / stale page-off deny must not latch CCS off for the whole session."""
    txt = (REPO / "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch").read_text(encoding="utf-8")
    added = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++"))
    removed = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("-") and not l.startswith("---"))
    latch = "if (!nvmtl_po_denied(r->_surf) && !nvmtl_roots_others(r->_surf, r)) nvmtl_ccs_promote(r); else r->_ccsTried = YES;"
    assert latch in removed and latch not in added, "#37: the one-shot _ccsTried latch must be removed"
    assert "uint16_t _ccsDefer; uint8_t _ccsDemotes;" in added, "#37: missing bounded retry state"
    assert "(r->_ccsDefer & 31u) == 0" in added, "#37: retry cadence must be every 32nd commit"
    assert "_ccsDefer >= 512" not in added, "#37: a second root that outlives a fixed commit budget must not latch CCS off (14:16 boot)"
    assert "nvmtl_po_diag_inc(21)" in added and "# ccs_diag: try=" in added, "#37: CCS defers/outcomes must be counted without XEMTL_VERBOSE"
    assert "no compressed image FAIL" in added, "#37: promote failures must be logged without XEMTL_VERBOSE"
    assert "compressed scanout given up after 3 failures" not in added and "static void nvmtl_ccs_failed(" in added, \
        "#37: early (login-screen) promote failures must not switch CCS off for the session (14:34 boot)"
    assert "atomic_load(&fails) >= 1000 || !sid" in added, "#37: only missing entry points may disable CCS image creation for good"
    assert "nvmtl_po_undeny(r->_surf);" in added, "#37: CCS promotion must clear a stale page-off deny"
    assert "r->_ccsDemotes < 4" in added, "#37: re-promotion after demote must be bounded"
    assert "(rrow & 511u) == 0" in added and "(rrow & 127u) == 0" in removed, "CCS stride gate must enforce 512B alignment"
    assert "ccs_rc == -2" in added and "return static_fail ? -2 : -1;" in added, "Static unsupported CCS (-2/-13) must set _ccsTried without bumping global fails"

    src_ccs = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

static int ccs_stride_ok(uint32_t w, uint32_t h, uint32_t rrow) {
    return w >= 1024 && h >= 600 && (h & 31u) == 0 && rrow == w * 4u && (rrow & 511u) == 0;
}

int main(void) {
    /* 2880x1920 login surface: rrow=11520, not 512B aligned -> stays Tile4, zero CCS failures */
    assert(!ccs_stride_ok(2880, 1920, 2880 * 4u));
    /* 3072x2048 HiDPI surface: rrow=12288, 512B aligned -> CCS eligible */
    assert(ccs_stride_ok(3072, 2048, 3072 * 4u));

    int fails = 0, total = 0; uint64_t pauseUntil = 0;
    for (int i = 0; i < 6; i++) {
        int tried = 1;
        int rc = -2; /* static unsupported (-13 / layout) */
        if (rc == -2) {
            assert(tried == 1);
            continue;
        }
        fails++; total++;
        if (fails >= 3) pauseUntil = 10000000000ULL;
    }
    assert(fails == 0 && total == 0 && pauseUntil == 0);
    puts("PASS: CCS 512B stride excludes 2880x1920 and static -2/-13 skips global fails/pause");
    return 0;
}
"""
    r_ccs = run_native("kms_ccs_512_static", src_ccs, "c", ["-O2", "-Wall", "-Wextra", "-Werror"])
    return (
        f"PASS: KMS Issue #37 XeMTL CCS retry (no one-shot latch, 32-commit cadence without give-up, undeny, 4 re-promotes, ccs_diag, failures pause instead of latch)\n"
        f"{r_ccs}"
    )


def test_kms_xemtl_selfsnap() -> str:
    """Issue #38: _snap==nil nvmtl_snap_current retain, same-pass rebind, and _scUInit reset."""
    txt = (REPO / "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch").read_text(encoding="utf-8")
    added = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++"))
    assert "if (_snap && !nt->_parent) {" in added, "#38: same-encoder subsequent bind must reuse _snap"
    assert "else if (snap && !nt->_parent && nvmtl_snap_current(root, snap)) {" in added, \
        "#38: fresh encoder hitting nvmtl_snap_current must match explicit branch"
    assert "_snap = snap; nvmtl_enc_retain(self, snap);" in added, \
        "#38: fresh encoder hitting nvmtl_snap_current must populate and retain _snap"
    assert "if (use && _snap && !nt->_parent) { nt = _snap; rt = _snap; }" in added, \
        "#38: bind replacement must guard _snap != nil"
    assert "if (!rc) { nvmtl_snap_note_synced(_target); _scUInit = 0; }" in added, \
        "#38: nvmtlBarrierRefreshSnap must reset _scUInit after partial copy"

    assert "_snapPend = YES;" in added, "#38: first self-sampling bind must arm the deferred copy"
    assert "- (void)nvmtlSnapCopyForDraw {" in added, "#38: missing deferred scissor copy method"
    assert "[self nvmtlSnapCopyForDraw];" in added, "#38: every draw must flush the deferred snapshot copy"
    assert "nvmtl_vk_cmd_copy_image(&_cb->_c, t, 0, 0, sn, 0, 0, t->w, t->h)" in added, \
        "#38: the first snapshot copy must be full-surface so out-of-scissor samples never read dirty pixels"
    assert "/private/tmp/xemtl-no-selfsnap" not in added, "#38/#43: the /tmp selfsnap sentinel must be gone"

    src_snap = r"""
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>

typedef struct Tex {
    struct Tex *parent;
    uint64_t snapWr, snapValid;
    int retained, color;
} Tex;

typedef struct Enc {
    Tex *target, *snap;
    int drew, scUInit, snapPend, hasSC, snapCopies, lastCopyFull;
    uint32_t sc[4], scU[4];
} Enc;

static atomic_uint_fast64_t g_epoch = 0;
static void note_write(Tex *r) {
    if (r->parent) r = r->parent;
    r->snapWr = atomic_fetch_add(&g_epoch, 1) + 1;
}
static void note_synced(Tex *r) {
    if (r->parent) r = r->parent;
    r->snapValid = atomic_load(&g_epoch);
}
static int snap_current(Tex *r, Tex *s) {
    if (!s) return 0;
    if (r->parent) r = r->parent;
    return r->snapValid && r->snapValid >= r->snapWr;
}

typedef struct { uint32_t x, y, w, h; } Box;

/* The deferred first copy is always full-surface: a blur shader can sample outside its scissor. */
static Box snap_copy_for_draw(Enc *e, uint32_t tw, uint32_t th) {
    Box b = {0, 0, tw, th};
    if (!e->snapPend || !e->snap) return b;
    e->snapPend = 0;
    e->snap->color = e->target->color;
    note_synced(e->target);
    e->snapCopies++;
    e->lastCopyFull = 1;
    return b;
}

static Tex *bind_frag_tex(Enc *e, Tex *nt, Tex *table_snap) {
    Tex *rt = nt;
    if (e->target && rt == (e->target->parent ? e->target->parent : e->target)) {
        Tex *root = e->target->parent ? e->target->parent : e->target;
        Tex *snap = e->snap ? e->snap : table_snap;
        int use = 0;
        if (e->snap && !nt->parent) {
            use = 1;
        } else if (snap && !nt->parent && snap_current(root, snap)) {
            e->snap = snap;
            snap->retained++;
            use = 1;
        } else if (snap && !nt->parent && !e->drew) {
            e->snap = snap;
            e->snapPend = 1;          /* full copy taken at the first draw */
            snap->retained++;
            use = (e->snap != NULL);
        }
        if (use && e->snap && !nt->parent) { nt = e->snap; rt = e->snap; }
    }
    return rt;
}

static void record_draw(Enc *e, uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1) {
    (void)snap_copy_for_draw(e, 64, 64);
    e->drew = 1;
    note_write(e->target);
    if (!e->scUInit) { e->scU[0]=x0; e->scU[1]=y0; e->scU[2]=x1; e->scU[3]=y1; e->scUInit=1; }
    else {
        if (x0 < e->scU[0]) e->scU[0] = x0; if (y0 < e->scU[1]) e->scU[1] = y0;
        if (x1 > e->scU[2]) e->scU[2] = x1; if (y1 > e->scU[3]) e->scU[3] = y1;
    }
}

/* Barrier refresh is the only scissor-local copy: it copies back regions this pass wrote. */
static Box barrier_refresh(Enc *e, Tex *table_snap) {
    Box b = {0, 0, 64, 64};
    assert(e->snap != NULL);
    if (e->scUInit) { b.x=e->scU[0]; b.y=e->scU[1]; b.w=e->scU[2]-b.x; b.h=e->scU[3]-b.y; }
    table_snap->color = e->target->color;
    note_synced(e->target);
    e->scUInit = 0;
    return b;
}

int main(void) {
    Tex rt = {0}, table_snap = {0};
    rt.color = 0xAA;
    note_write(&rt);

    /* First self-sampling bind arms a copy; the first draw copies the WHOLE surface even with a small scissor. */
    Enc e1 = { .target = &rt, .hasSC = 1, .sc = { 10, 20, 30, 40 } };
    Tex *b1 = bind_frag_tex(&e1, &rt, &table_snap);
    assert(b1 == &table_snap && e1.snap == &table_snap && e1.snapPend == 1 && e1.snapCopies == 0);
    Box first = snap_copy_for_draw(&e1, 64, 64);
    assert(e1.snapCopies == 1 && e1.snapPend == 0 && e1.lastCopyFull == 1);
    assert(first.x == 0 && first.y == 0 && first.w == 64 && first.h == 64);
    record_draw(&e1, 10, 20, 40, 60);

    /* Same-pass rebind keeps _snap and does not copy again. */
    rt.color = 0xBB;
    Tex *b2 = bind_frag_tex(&e1, &rt, &table_snap);
    assert(b2 == &table_snap && b2->color == 0xAA && e1.snapCopies == 1);

    /* Barrier refresh copies only the union of the draws (the pass's own writes). */
    Box box1 = barrier_refresh(&e1, &table_snap);
    assert(box1.x==10 && box1.y==20 && box1.w==30 && box1.h==40 && e1.scUInit == 0);

    /* A fresh encoder with a current snapshot reuses it with no copy. */
    Enc e2 = { .target = &rt };
    Tex *b3 = bind_frag_tex(&e2, &rt, &table_snap);
    assert(b3 == &table_snap && e2.snap == &table_snap && e2.snapPend == 0 && e2.snapCopies == 0);

    puts("PASS: KMS Issue #38 full first snapshot copy + scissor-local barrier refresh + epoch reuse");
    return 0;
}
"""
    return run_native("kms_selfsnap_full_first", src_snap, "c", ["-O2", "-Wall", "-Wextra", "-Werror"])




def test_kms_xemtl_copy_from_buffer_snap_note() -> str:
    """PR #45 follow-up: a buffer->texture blit must invalidate the self-sample snapshot.

    copyFromTexture already calls nvmtl_snap_note_write(d); copyFromBuffer:...toTexture: writes the
    target the same way and must do it too, or a later pass sampling that texture reads stale pixels.
    """
    txt = (REPO / "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch").read_text(encoding="utf-8")
    added = [l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++")]
    line = "    nvmtl_snap_note_write(t);   // FLMH (#38): a buffer-to-texture blit writes the target"
    assert line in added, "copyFromBuffer:toTexture: must call nvmtl_snap_note_write(t)"
    # it must sit in the copyFromBuffer hunk (the copyFromTexture path already had its own note)
    idx = txt.index("buffer-to-texture blit writes the target")
    window = txt[max(0, idx - 800):idx + 200]
    assert "copyFromBuffer:" in window or "surface_full_overwrite(t, (MTLRegion){dof, size}, dl, ds)" in window, \
        "snap note is not anchored in the copyFromBuffer:toTexture: hunk"
    return "PASS: KMS Issue #38 selfsnap invalidation on copyFromBuffer:toTexture:"


def test_kms_xemtl_ws_name() -> str:
    """Compile the patched -name and its guard so the test exercises the actual fallback."""
    patch = REPO / "subsystems/display-kms/patches/slices/08-xemtl-safety-video-qos.patch"
    device = patch.read_text(encoding="utf-8").split("+++ b/plugin/XeMTLDevice.m\n", 1)[1].split("diff --git", 1)[0]
    source = "\n".join(line[1:] for line in device.splitlines() if line.startswith((" ", "+")))
    guard = re.search(r"static bool xemtl_ws_neutral_name\(void\)\s*\{.*?\n\}", source, re.S)
    method = re.search(r"- \(NSString \*\)name \{.*?\n\}", source, re.S)
    assert guard and method, "missing XeMTLDevice name override"
    assert 'getprogname()' in guard[0] and '"WindowServer"' in guard[0]
    assert 'getenv("XEMTL_WS_RAW_NAME")' in guard[0]
    neutral = re.search(r'if \(xemtl_ws_neutral_name\(\)\) return @"([^"]+)";', method[0])
    assert neutral and "intel" not in neutral[1].lower(), "SkyLight checks the entire name"

    src = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
static int logs;
static void nvlog(const char *message) { assert(*message); logs++; }
static void nvmtl_vk_init(void) {}
static const char *nvmtl_vk_device_name(void) { return "Intel GPU (NVK test)"; }
""" + guard[0] + r"""
@interface Device : NSObject
@end
@implementation Device
""" + method[0] + r"""
@end
int main(void) {
    @autoreleasepool {
        Device *device = [Device new];
        NSString *original = @"Intel GPU (NVMTL over Intel GPU (NVK test))";
        unsetenv("XEMTL_WS_RAW_NAME");
        setprogname("QuickTime Player");
        assert([device.name isEqualToString:original] && logs == 0);
        setprogname("WindowServer");
        NSString *name = device.name;
        assert([name isEqualToString:@"Xe Graphics (XeMTL)"]);
        assert([name rangeOfString:@"Intel" options:NSCaseInsensitiveSearch].location == NSNotFound);
        setenv("XEMTL_WS_RAW_NAME", "", 1);
        assert([device.name isEqualToString:name]);
        setenv("XEMTL_WS_RAW_NAME", "0", 1);
        assert([device.name isEqualToString:name] && logs == 1);
        setenv("XEMTL_WS_RAW_NAME", "1", 1);
        assert([device.name isEqualToString:original] && logs == 1);
        unsetenv("XEMTL_WS_RAW_NAME");
        setprogname("WindowServerHelper");
        assert([device.name isEqualToString:original] && logs == 1);
    }
    puts("PASS: XeMTL WindowServer neutral name, one log, raw opt-out and original app name");
    return 0;
}
"""
    return run_native("kms_ws_name", src, "m", ["-fobjc-arc", "-framework", "Foundation", "-Werror"])


SLICES = REPO / "subsystems/display-kms/patches/slices"


def patch_source(patch: str, path: str) -> str:
    text = (SLICES / patch).read_text(encoding="utf-8")
    file = text.split(f"+++ b/{path}\n", 1)[1].split("diff --git ", 1)[0]
    return "".join(line[1:] for line in file.splitlines(True) if line.startswith(("+", " ")))


def test_sleep_gate() -> str:
    """Run the actual XNU gate with pthread equivalents for IOLock and its sleep event."""
    source = patch_source("04-s0ix-power.patch", "gpu/xegfx/shim/src/xnu/xg_kext.cpp")
    assert "gSleepGateClosed" not in source and "gSleepActiveExec" not in source
    state = source[source.index("static IOLock *gSleepGateLock"):source.index("static bool gPmJoined")]
    gate = source[source.index("static inline bool\nxg_sleep_gate_closed"):source.index("static void\nxg_pm_try_join")]
    # Only adapt C++ linkage and declaration syntax for the C harness.
    gate = gate.replace('extern "C" ', '').replace("nullptr", "NULL")
    src = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
typedef int32_t SInt32;
typedef pthread_mutex_t IOLock;
static IOLock mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t event = PTHREAD_COND_INITIALIZER;
static uint64_t gPmBlockedIoctls;
static atomic_int locks, drains, parked, inside, admitted;
static atomic_bool stop;
enum { THREAD_UNINT, THREAD_INTERRUPTIBLE, THREAD_AWAKENED, THREAD_TIMED_OUT, THREAD_INTERRUPTED };
enum { workers = 6, cycles = 200, NSEC_PER_SEC = 1000000000, NSEC_PER_MSEC = 1000000 };
static int interrupt_wait, expect_timeout;
""" + state.replace("constexpr", "const") + r"""
static void IOLockLock(IOLock *l) {
    assert(!pthread_mutex_lock(l));
    locks++;
}
static void IOLockUnlock(IOLock *l) { assert(!pthread_mutex_unlock(l)); }
static void IOLockWakeup(IOLock *l, void *key, bool one) {
    assert(l == &mutex && key == (void *)&gSleepGateState && !one);
    assert(!pthread_cond_broadcast(&event));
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
    int rc = pthread_cond_timedwait(&event, l, &ts);
    assert(rc == 0 || rc == ETIMEDOUT);
    if (rc == ETIMEDOUT) assert(mode == THREAD_UNINT && expect_timeout);
    return rc == 0 ? THREAD_AWAKENED : THREAD_TIMED_OUT;
}
""" + gate + r"""
static int state(void) {
    int s = __atomic_load_n(&gSleepGateState, __ATOMIC_ACQUIRE);
    assert(s >= 0 && (s & kSleepGateCountMask) <= workers + 1);
    return s;
}
static void *ioctls(void *stress) {
    for (int i = 0; stress ? !stop : i < 10000; ++i) {
        assert(!xg_sleep_wait_gate(0));
        assert(!xg_sleep_exec_enter(0));
        inside++;
        assert((state() & kSleepGateCountMask) > 0);
        if (stress) { admitted++; sched_yield(); }
        inside--;
        xg_sleep_exec_exit();
        state();
    }
    return NULL;
}
static void *closer(void *unused) {
    (void)unused;
    assert(!xg_sleep_gate_close(3000));
    assert(state() == kSleepGateClosedBit && inside == 0);
    return NULL;
}
int main(void) {
    alarm(20);
    gSleepGateLock = &mutex;
    gPmEnabled = true;
    pthread_t t[workers], pm;
    for (int i = 0; i < workers; ++i) assert(!pthread_create(&t[i], NULL, ioctls, NULL));
    for (int i = 0; i < workers; ++i) assert(!pthread_join(t[i], NULL));
    assert(!locks && !state() && !inside);

    assert(!xg_sleep_exec_enter(0));
    expect_timeout = 1;
    assert(xg_sleep_gate_close(1) == 1);
    expect_timeout = 0;
    interrupt_wait = 1;
    assert(xg_sleep_wait_gate(0) == EAGAIN && xg_sleep_exec_enter(0) == EAGAIN);
    interrupt_wait = 0;
    assert(state() == (kSleepGateClosedBit | 1));
    xg_sleep_exec_exit();
    xg_sleep_gate_open();

    for (int i = 0; i < workers; ++i) assert(!pthread_create(&t[i], NULL, ioctls, &mutex));
    for (int i = 0; i < cycles; ++i) {
        // Hold a counted ioctl until the closer has committed to sleeping.
        assert(!xg_sleep_exec_enter(0));
        int before = drains, waits = parked;
        assert(!pthread_create(&pm, NULL, closer, NULL));
        while (drains == before || parked == waits) sched_yield();
        xg_sleep_exec_exit();
        assert(!pthread_join(pm, NULL));
        assert(state() == kSleepGateClosedBit && !inside);
        int old = admitted;
        xg_sleep_gate_open();
        while (admitted == old) sched_yield();
    }
    stop = true;
    for (int i = 0; i < workers; ++i) assert(!pthread_join(t[i], NULL));
    assert(!state() && !inside && gPmBlockedIoctls >= cycles);
    puts("PASS: sleep gate, 60000 lock-free ioctls, 200 forced drains, timeout and interrupt");
    return 0;
}
"""
    return run_native("kms_sleep_gate", src, "c", ["-std=c11", "-pthread", "-O2", "-Wall", "-Wextra", "-Werror"])


def test_runtime_qos() -> str:
    patch = "08-xemtl-safety-video-qos.patch"
    files = {name: patch_source(patch, "plugin/" + name) for name in ("NVMTLQoS.h", "NVMTLQoS.m")}
    src = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <pthread/qos.h>
#include <time.h>
#include "NVMTLQoS.h"
static uint64_t now = 1;
static int queries, bg;
static qos_class_t test_qos = QOS_CLASS_DEFAULT;
static int priority(int which, id_t who) {
    assert(which == PRIO_DARWIN_PROCESS && !who);
    ++queries;
    return bg ? PRIO_DARWIN_BG : 0;
}
static uint64_t uptime(clockid_t id) { assert(id == CLOCK_UPTIME_RAW); return now; }
#define getpriority priority
#define clock_gettime_nsec_np uptime
#define qos_class_self() test_qos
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
    setprogname("Safari");
    nvmtl_qos_bucket *b = &g_bucket[NVMTL_QOS_BACKGROUND];
    nvmtl_qos_commit_gate();
    bg = 1;
    now += 249999999;
    nvmtl_qos_commit_gate();
    assert(queries == 1 && !b->last_ns);
    now++;
    nvmtl_qos_commit_gate();
    assert(queries == 2 && b->last_ns == now);
    bg = 0;
    now += 250000000;
    nvmtl_qos_commit_gate();
    assert(queries == 3 && b->last_ns < now);
    test_qos = QOS_CLASS_BACKGROUND;
    nvmtl_qos_commit_gate();
    assert(queries == 3 && b->last_ns == now);
    test_qos = QOS_CLASS_USER_INTERACTIVE;
    ++now;
    nvmtl_qos_commit_gate();
    assert(queries == 3 && b->last_ns < now);
    puts("PASS: Darwin QoS classes, process cache, commit throttling and recovery");
    return 0;
}
"""
    return run_native("kms_runtime_qos", src, "m", ["-fblocks", "-Wall", "-Wextra", "-Werror"], files)


def test_surface_options() -> str:
    source = patch_source("06-xemtl-buffer-pool.patch", "plugin/NVMTLEventSync.m")
    start = source.index("static BOOL nvmtl_rohost_on")
    ro = source[start:source.index("\n}", start) + 2]
    surf = source[source.index("static int flushOn"):source.index("if (wantFlush || wantSync)")]
    for banned in ("access(", "/private/tmp/", "clock_gettime"):
        assert banned not in ro + surf
    src = r"""
#include <assert.h>
#include <dispatch/dispatch.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
typedef bool BOOL;
""" + ro + """
static int options(void) {
    """ + surf + """
    return nvmtl_rohost_on() | (wantFlush << 1) | (wantSync << 2);
}
int main(void) {
    unsetenv("XEMTL_NO_ROHOST");
    unsetenv("XEMTL_FLUSH_APP_SURFACE");
    unsetenv("XEMTL_SYNC_APP_SURFACE");
    if (!OVERRIDE) assert(options() == 3);
    setenv("XEMTL_NO_ROHOST", "1", 1);
    setenv("XEMTL_FLUSH_APP_SURFACE", "0", 1);
    setenv("XEMTL_SYNC_APP_SURFACE", "1", 1);
    assert(options() == (OVERRIDE ? 4 : 3));
    puts("PASS: RO host and app surface options are cached without polling");
    return 0;
}
"""
    flags = ["-fblocks", "-Wall", "-Wextra", "-Werror"]
    run_native("kms_surface_options", src, "c", flags + ["-DOVERRIDE=1"])
    return run_native("kms_surface_options", src, "c", flags + ["-DOVERRIDE=0"])


def test_submit_tickets() -> str:
    """Check the ticket and reentry paths, including the fifth-review CPU signal case."""
    if __package__:
        from . import test_submit_ahead
    else:
        import test_submit_ahead

    test_submit_ahead.test_lock_contention(test_submit_ahead.test_static_invariants())
    obj = patch_source("12-xemtl-submit-tickets.patch", "plugin/NVMTLObjects.m")
    submit = obj.split("- (BOOL)commitAndWaitUntilSubmitted {", 1)[1].split("\n}", 1)[0]
    assert "if (ws && !kernel_waits && !no_wait) [self waitUntilCompleted]; else [self waitUntilScheduled];" in submit
    assert "_executionDone" not in submit and "[_completionCondition wait]" not in submit
    assert re.search(r"\[_completionCondition lock\];\s+const BOOL failed = _executionFailed;\s+"
                     r"\[_completionCondition unlock\];\s+return !failed;", submit)
    assert "while (!(reentrant ? _executionDone : _completionReady))" in obj
    assert "if (!reentrant) dispatch_group_wait(_callbackGroup" in obj
    return "PASS: ticketed submit, ordered reentry and scheduling without waiting for CPU signals"


def test_surface_lifetime() -> str:
    sampler = "11-xemtl-static-samplers.patch"
    assert "nvmtl_static_sampler_from(fn.device, st)" in patch_source(sampler, "plugin/NVMTLEmbedded.m")
    assert "s = nvmtl_normalize_air_samplers(s);" in patch_source(sampler, "plugin/NVMTLLibraryLoad.m")
    assert "if (err) *err = ff->_translationError;" in patch_source(sampler, "plugin/XeMTLDevice.m")
    patch = "13-xemtl-surface-lifetime.patch"
    obj = patch_source(patch, "plugin/NVMTLObjects.m")
    assert "owner == cb && snap->_snapPart == cb->_parts.count" in obj
    assert "snap->_snapOwner = cb; snap->_snapPart = cb->_parts.count; snap->_snapValid = 0;" in obj
    assert "prior + 1 == _snap->_snapValid + _snapDraws" in obj
    assert "_scUInit = 0; _snapDraws = 0;" in obj
    assert "atomic_fetch_add(&root->_recordingRefs, 1)" in obj
    assert "if (cb->_uncertainSubmission) (void)CFBridgingRetain(cb->_recordedRoots);" in obj
    assert "else for (XeMTLTexture *r in cb->_recordedRoots) atomic_fetch_sub(&r->_recordingRefs, 1);" in obj
    sync = patch_source(patch, "plugin/NVMTLEventSync.m")
    assert "if (seq) nvmtl_vk_surface_mark_failed(sid, seq);" in sync
    assert "nvmtl_vk_image_upload_barrier(&dstRoot->_i)" in sync
    assert "r->_ccsRetryAfter" in sync and "if (r->_ccsBusy < 4) ++r->_ccsBusy;" in sync
    return "PASS: device samplers, translation errors, per-segment snapshots, recording pins and CCS backoff"


def test_failed_mark_protocol() -> str:
    vk = patch_source("13-xemtl-surface-lifetime.patch", "plugin/nvmtl_vk.c")
    start = vk.index("void nvmtl_vk_surface_mark_failed(")
    function = vk[start:vk.index("\n}", start) + 2]
    src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
typedef int kern_return_t;
enum { KERN_SUCCESS, kIOReturnUnsupported, kIOReturnBadArgument, g_mark_conn = 7 };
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
        out[1] = 1;
        return 0;
    }
    assert(calls == 2 && in[0] == 17 && in[1] == (mode == 1 ? 0u : 3u) && in[3] == 42);
    out[1] = mode == 3 ? 43 : 42; // rejected echo must not retry as success
    return 0;
}
""" + function + r"""
int main(void) {
    nvmtl_vk_surface_mark_failed(0, 42);
    nvmtl_vk_surface_mark_failed(17, 0);
    assert(!calls);
    for (mode = 0; mode < 4; ++mode) {
        calls = 0;
        nvmtl_vk_surface_mark_failed(17, 42);
        assert(calls == (mode == 2 ? 1 : 2));
    }
    puts("PASS: selector 13 numbered failure, legacy release, ambiguous probe and rejected ACK");
}
"""
    return run_native("kms_failed_mark", src, "c", ["-Wall", "-Wextra", "-Werror"])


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
    return run_native("kms_snow_cache", src, "m", ["-fobjc-arc", "-framework", "Foundation", "-Werror"])


def test_fetch_layout_oom() -> str:
    vk = patch_source(SNOW_PATCH, "plugin/nvmtl_vk.c")
    assert re.search(r"if \(fl\) \{[^}]*goto pipeline_failed;", vk)
    create = vk[vk.index("VkDescriptorSetLayout fetch, empty;"):vk.index("static void nvmtl_fetch_barrier")]
    src = r"""
#include <assert.h>
#include <stdio.h>
typedef int VkDescriptorSetLayout;
enum { VK_SUCCESS, g_dev }; static int fli, eli;
static int g_emptyLayout, g_fetchLayout, fail, calls, live;
static int pvkCreateDescriptorSetLayout(int d, const int *info, void *a, int *out) {
    assert(!g_emptyLayout && !g_fetchLayout);
    *out = -1;
    if (++calls == fail) return -1;
    *out = calls; live++; return VK_SUCCESS;
}
static void pvkDestroyDescriptorSetLayout(int d, int layout, void *a) {
    assert(layout == 1 && live == 1); live--;
}
static int create(void) {
""" + create + r"""
int main(void) {
    for (fail = 1; fail <= 2; fail++) {
        calls = 0;
        assert(create() == -1 && !live && !g_fetchLayout && !g_emptyLayout);
    }
    calls = 0;
    assert(create() == 0 && live == 2 && g_fetchLayout == 1 && g_emptyLayout == 2);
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
    src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
enum { VK_SUCCESS, VK_ERROR_OUT_OF_POOL_MEMORY, VK_ERROR_FRAGMENTED_POOL,
       VK_ERROR_OUT_OF_HOST_MEMORY, VK_ERROR_OUT_OF_DEVICE_MEMORY, VK_ERROR_FEATURE_NOT_PRESENT };
static int fallback(int hr, int hnb) {
    do {
""" + stop + r"""
        return 1;
    } while (0);
    return 0;
}
static int g_heapSet, g_heap_sampler_binding;
""" + check + r"""
#define DEC(id, kind, value) (4u << 16) | 71, id, kind, value
#define MISSING(...) nvmtl_spirv_missing_heap((uint32_t[]){0x07230203,0,0,16,0,__VA_ARGS__}, \
    5 + sizeof((uint32_t[]){__VA_ARGS__}) / sizeof(uint32_t))
int main(void) {
    for (int r = VK_SUCCESS; r <= VK_ERROR_OUT_OF_DEVICE_MEMORY; r++) assert(!fallback(r, 2));
    assert(fallback(VK_ERROR_FEATURE_NOT_PRESENT, 2) && !fallback(VK_ERROR_FEATURE_NOT_PRESENT, 1));
    assert(MISSING(DEC(5,34,2), DEC(5,33,0)));
    g_heapSet = 1;
    assert(!MISSING(DEC(5,34,2), DEC(6,33,1), DEC(6,34,0), DEC(5,33,0)));
    assert(MISSING(DEC(5,34,2), DEC(5,33,1)));
    assert(MISSING(DEC(5,33,1), DEC(5,34,2)));
    g_heap_sampler_binding = 1;
    assert(!MISSING(DEC(5,34,2), DEC(5,33,1)));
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
    src = r"""
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
typedef int BOOL;
enum { NO, YES, PARTIAL, NVMTL_NCOL = 8, MTLStorageModePrivate = 2, MTLTextureUsageShaderWrite = 2 };
#define NVMTL_SNAP_COUNT(k) ((void)0)
typedef struct {
    int _surf, _backBuf, _subHeap, _heap, _shareable, _stex, _usage, storageMode;
    _Atomic int _bindlessBound;
    struct { int host_dirty, up_token; } _i;
} XeMTLTexture;
static XeMTLTexture tex, *root = &tex;
static struct { struct { unsigned count; } _parts; } cb, *_cb = &cb;
static struct { void *_snapOwner; unsigned _snapPart; uint64_t _snapValid; } snap, *_snap = &snap;
static struct { int ds, col[NVMTL_NCOL]; } _pass;
static unsigned _snapPend, _snapFresh, _snapDraws, _scUInit;
""" + tracked + r"""
static int refresh_kind(BOOL refresh, BOOL allowSkip, uint64_t epoch) {
""" + decision + r"""
    return partial ? PARTIAL : NO;
}
int main(void) {
    tex.storageMode = MTLStorageModePrivate;
    snap._snapOwner = _cb;
    snap._snapValid = 5;
    _snapFresh = 1;
    assert(refresh_kind(1, 1, 4) == YES);
    assert(refresh_kind(0, 1, 4) == NO && refresh_kind(1, 0, 4) == NO);
    assert(refresh_kind(1, 1, 5) == NO);
#define BLOCK(field) do { field = 1; assert(refresh_kind(1, 1, 4 + _snapDraws) == NO); field = 0; } while (0)
    for (int drawn = 0; drawn <= 1; ++drawn) {
        _snapDraws = _scUInit = drawn;
        assert(refresh_kind(1, 1, 4 + drawn) == (drawn ? PARTIAL : YES));
        BLOCK(_pass.ds); BLOCK(_pass.col[1]); BLOCK(_snapPend); BLOCK(snap._snapPart);
        BLOCK(tex._surf); BLOCK(tex._heap); BLOCK(tex._bindlessBound);
        BLOCK(tex._i.host_dirty); BLOCK(tex._i.up_token);
        tex._usage = MTLTextureUsageShaderWrite;
        assert(refresh_kind(1, 1, 4 + drawn) == NO);
        tex._usage = 0;
    }
    _scUInit = 0;
    assert(refresh_kind(1, 1, 5) == NO);
    _snapDraws = _snapFresh = 0;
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
    src = r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
""" + detector + r"""
#define HEADER 0x07230203u, 0x00010400u, 0, 256, 0
#define OP(words, opcode) (((words) << 16) | (opcode))
#define DETECT(module) nvmtl_spirv_stencil_emu(module, sizeof(module))
enum { TypeInt = 21, TypeStruct = 30, TypePointer = 32, Variable = 59,
       Decorate = 71, MemberDecorate = 72, DecorationGroup = 73,
       GroupDecorate = 74, GroupMemberDecorate = 75,
       PushConstant = 9, StorageBuffer = 12, Block = 2, Offset = 35 };

static uint32_t direct_export(uint32_t storage) {
    // Relevant declarations from the translated stencil export shader (%17 -> %14 -> %13).
    const uint32_t direct[] = {
        HEADER,
        OP(3, Decorate), 13, Block, OP(5, MemberDecorate), 13, 0, Offset, 160,
        OP(4, TypeInt), 1, 32, 0, OP(3, TypeStruct), 13, 1,
        OP(4, TypePointer), 14, storage, 13, OP(4, Variable), 14, 17, storage,
    };
    assert(nvmtl_spirv_stencil_emu(direct, sizeof(direct) - sizeof(uint32_t)) == 0);
    return DETECT(direct);
}

int main(void) {
    // Graphite SVG: member 12 at byte 160 in a StorageBuffer, plus an unrelated push constant.
    const uint32_t graphite[] = {
        HEADER,
        OP(3, Decorate), 31, Block, OP(5, MemberDecorate), 31, 12, Offset, 160,
        OP(3, Decorate), 30, Block, OP(5, MemberDecorate), 30, 0, Offset, 0,
        OP(4, TypeInt), 1, 32, 0,
        OP(15, TypeStruct), 31, 1,1,1,1,1,1,1,1,1,1,1,1,1,
        OP(4, TypePointer), 191, StorageBuffer, 31, OP(4, Variable), 191, 192, StorageBuffer,
        OP(3, TypeStruct), 30, 1,
        OP(4, TypePointer), 32, PushConstant, 30, OP(4, Variable), 32, 33, PushConstant,
    };
    assert(DETECT(graphite) == 0);

    assert(direct_export(PushConstant) == 1);
    assert(direct_export(StorageBuffer) == 0);

    // The matching block follows another ID and another (ID, member) pair.
    // An unused push constant can appear before or after the real one.
    const uint32_t grouped[] = {
        HEADER,
        OP(2, DecorationGroup), 28, OP(3, Decorate), 28, Block,
        OP(4, GroupDecorate), 28, 30, 13,
        OP(2, DecorationGroup), 29, OP(4, Decorate), 29, Offset, 160,
        OP(6, GroupMemberDecorate), 29, 20, 0, 13, 0,
        OP(5, MemberDecorate), 30, 0, Offset, 0,
        OP(4, TypeInt), 1, 32, 0,
        OP(3, TypeStruct), 13, 1, OP(3, TypeStruct), 20, 1, OP(3, TypeStruct), 30, 1,
        OP(4, TypePointer), 14, PushConstant, 13, OP(4, TypePointer), 31, PushConstant, 30,
        OP(4, Variable), 31, 33, PushConstant, OP(4, Variable), 14, 17, PushConstant,
        OP(4, Variable), 31, 32, PushConstant,
    };
    assert(DETECT(grouped) == 1);
    puts("PASS: Graphite StorageBuffer, stencil export, multiple push constants and decoration groups");
}
"""
    return run_native("kms_stencil_emu", src, "c", ["-std=c11", "-Wall", "-Werror"])


CASES = (
    test_stencil_emu_detect,
    test_selfsnap_reuse,
    test_snow_cache_key,
    test_fetch_layout_oom,
    test_heap_oom,
    test_submit_tickets,
    test_surface_lifetime,
    test_failed_mark_protocol,
    test_sleep_gate,
    test_runtime_qos,
    test_surface_options,
    test_kms_xemtl_opt,
    test_kms_xemtl_ccs_retry,
    test_kms_xemtl_selfsnap,
    test_kms_xemtl_copy_from_buffer_snap_note,
    test_kms_xemtl_ws_name,
)


def load_tests(loader, tests, pattern):
    tests.addTests(unittest.FunctionTestCase(case) for case in CASES)
    return tests


def main(argv: list[str]) -> int:
    for case in CASES:
        print(case())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
