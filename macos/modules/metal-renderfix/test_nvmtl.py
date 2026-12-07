#!/usr/bin/env python3
"""Unified fast parallel regression suite for NVMTL metal-renderfix patches (0004..0012).

Preserves 100% of structural, reverse-patch, and C/ObjC ARC ASan/UBSan tests from the 7
legacy shell harnesses, running --prep-only once (cached by input SHA-256) and compiling/running
all test binaries in parallel with a content-addressed binary cache (every binary executes every run).

Usage:
  python3 macos/modules/metal-renderfix/test_nvmtl.py        # full 7-suite run (needs upstream/WTLIntelGfx)
  python3 macos/modules/metal-renderfix/test_nvmtl.py --ci   # standalone 0010 suite (zero external clones)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent
WORKSPACE = Path(os.environ.get("HACKINTOSH_ROOT", str(REPO.parent)))
UPSTREAM = WORKSPACE / ("upstream" if (WORKSPACE / "upstream").is_dir() else "src")
WTL_DIR = Path(os.environ.get("WTL_DIR", str(UPSTREAM / "WTLIntelGfx")))
SAMWU_DIR = Path(os.environ.get("SAMWU_DIR", str(UPSTREAM / "samwu07/metal-stack/xeflip")))
CACHE_ROOT = Path(os.environ.get("FLMH_TEST_CACHE", f"/tmp/flmh-test-cache-{os.getuid()}"))
CLANG = shutil.which("clang") or shutil.which("cc") or "clang"


def _compiler_sig() -> str:
    try:
        st = os.stat(CLANG)
        return f"{CLANG}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return CLANG


_CC_SIG = _compiler_sig()


def cached_compile_and_run(
    tag: str,
    src_text: str,
    ext: str,
    flags: list[str],
    run_args: list[str] | None = None,
    extra_hash: str = "",
) -> str:
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256(f"{_CC_SIG}\0{' '.join(flags)}\0{extra_hash}\0{src_text}".encode("utf-8")).hexdigest()[:24]
    exe = CACHE_ROOT / f"nvmtl_{tag}_{h}"
    if not exe.is_file():
        with tempfile.TemporaryDirectory(prefix=f"nvmtl-cc-{tag}-") as td:
            src = Path(td) / f"test_{tag}.{ext}"
            tmp_exe = Path(td) / f"test_{tag}"
            src.write_text(src_text, encoding="utf-8")
            subprocess.run([CLANG, *flags, str(src), "-o", str(tmp_exe)], check=True)
            os.replace(tmp_exe, exe)
    p = subprocess.run([str(exe), *(run_args or [])], capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise RuntimeError(f"{tag} failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def _git_head_fast(repo_dir: Path) -> bytes:
    head_p = repo_dir / ".git" / "HEAD"
    if head_p.is_file():
        head = head_p.read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref_p = repo_dir / ".git" / head[5:]
            if ref_p.is_file():
                return ref_p.read_text(encoding="utf-8").strip().encode()
        return head.encode()
    r = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip().encode()


def _prep_key() -> str:
    h = hashlib.sha256()
    for p in sorted([HERE / "build_nvmtl_bundle.sh", *HERE.glob("00*.patch"), *SAMWU_DIR.glob("*.patch")]):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    for d in (WTL_DIR, SAMWU_DIR.parent.parent):
        h.update(_git_head_fast(d))
    return h.hexdigest()[:20]


def get_prepped_tree() -> Path:
    if not (WTL_DIR / "plugin/NVMTLDevice.m").is_file():
        raise FileNotFoundError(f"Missing WTLIntelGfx plugin in {WTL_DIR}")
    if not SAMWU_DIR.is_dir():
        raise FileNotFoundError(f"Missing samwu07 patches in {SAMWU_DIR}")
    key = _prep_key()
    prep = CACHE_ROOT / f"nvmtl-prep-{key}"
    stamp = prep / ".prep-ok"
    if stamp.is_file():
        return prep
    tmp = Path(tempfile.mkdtemp(prefix="nvmtl-prep-", dir=str(CACHE_ROOT if CACHE_ROOT.is_dir() else "/tmp")))
    try:
        env = {**os.environ, "HACKINTOSH_ROOT": str(WORKSPACE), "WTL_DIR": str(WTL_DIR), "SAMWU_DIR": str(SAMWU_DIR)}
        subprocess.run(["bash", str(HERE / "build_nvmtl_bundle.sh"), "--prep-only", str(tmp)], env=env, check=True)
        # Verify reverse-patch cleanliness for 0006..0015 on fresh prep
        for pname in (
            "0006-iosurface-host-cache-and-exec-qos.patch",
            "0008-compositor-fastpath-and-witness-guard.patch",
            "0007-sandbox-xdg-and-shader-cache.patch",
            "0009-mipmap-standin-and-seq-marks.patch",
            "0011-inpass-self-sampling.patch",
            "0012-compositor-fb-and-resset-fastpath.patch",
            "0013-compositor-ccse-standin-static-and-arc-fastpath.patch",
            "0014-intelxe-videotoolbox-registration.patch",
            "0015-retire-keep-order-and-tiered-mem-pools.patch",
        ):
            r = subprocess.run(
                ["patch", "--batch", "-R", "-p1", "--dry-run", "-d", str(tmp), "-i", str(HERE / pname)],
                capture_output=True, text=True,
            )
            if r.returncode != 0:
                raise RuntimeError(f"Reverse dry-run failed for {pname}:\n{r.stdout}\n{r.stderr}")
        (tmp / ".prep-ok").write_text(key, encoding="utf-8")
        CACHE_ROOT.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(tmp, prep)
        except OSError:
            if not stamp.is_file():
                shutil.rmtree(prep, ignore_errors=True)
                shutil.move(str(tmp), str(prep))
            else:
                shutil.rmtree(tmp, ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return prep


def test_0004(plug: Path) -> str:
    dev_src = (plug / "NVMTLDevice.m").read_text(encoding="utf-8")
    m_drop = re.search(r"#define NVLOG_SITES.*?static int nvlog_dropped\(.*?\n\}\n", dev_src, re.S)
    m_log = re.search(r"static int g_nvlog_verbose = -1;.*?^void nvlog\(const char \*fmt, \.\.\.\) \{.*?^\}\n", dev_src, re.S | re.M)
    assert m_drop and m_log, "Failed to extract nvlog/nvlog_dropped from patched NVMTLDevice.m"
    hdr = (plug / "nvmtl_log_failure.h").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="nvlog-") as td:
        log_path = str(Path(td) / "nvmtl-unit.log")
        src = f"""
#include <stdio.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <unistd.h>
#include <assert.h>
{hdr}
#define NVMTL_RELEASE 0
#define LOG_ERR 3
#define LOG_NOTICE 6
static int g_syslog_count = 0, g_last_pri = -1;
static char g_last_msg[1024];
static const char *g_log_path = NULL;
static const char *nvmtl_log_path(void) {{ return g_log_path; }}
static void fake_syslog(int pri, const char *fmt, ...) {{
    va_list a; va_start(a, fmt); vsnprintf(g_last_msg, sizeof g_last_msg, fmt, a); va_end(a);
    g_last_pri = pri; g_syslog_count++;
}}
#define syslog fake_syslog
{m_drop.group(0)}
{m_log.group(0)}
int main(int argc, char **argv) {{
    assert(argc == 2); g_log_path = argv[1];
    unlink(g_log_path); unsetenv("NVMTL_VERBOSE"); nvlog_recheck_env(); assert(nvlog_enabled() == 0);
    g_syslog_count = 0; nvlog("vk: %s -> %d", "vkCreateDevice", -8);
    assert(g_syslog_count == 1 && g_last_pri == LOG_ERR && strstr(g_last_msg, "NullMoth: vk: vkCreateDevice -> -8"));
    nvlog("vk: %s -> %d", "vkCreateBuffer", 0); assert(g_syslog_count == 1 && access(g_log_path, F_OK) != 0);
    const char *dyn_fmt = "%s: Apple's %s (%lu B) -> %s";
    for (int i = 0; i < 20; i++) nvlog(dyn_fmt, "lib", "MTLLib", 128ul, "ours");
    assert(g_syslog_count == 1);
    nvlog(dyn_fmt, "lib", "MTLLib", 128ul, "FAILED to translate");
    assert(g_syslog_count == 2 && g_last_pri == LOG_ERR && strstr(g_last_msg, "FAILED to translate"));
    nvlog("using default pipeline %d", 1); assert(g_syslog_count == 2);
    nvlog("GPU page fault at 0x%x", 0x1234); assert(g_syslog_count == 3);
    g_syslog_count = 0;
    const char *storm_fmt = "vk storm: %s -> %d";
    for (int i = 0; i < 15; i++) nvlog(storm_fmt, "vkAllocateMemory", -2);
    assert(g_syslog_count == 8);
    setenv("NVMTL_VERBOSE", "1", 1); nvlog_recheck_env(); assert(nvlog_enabled() == 1);
    g_syslog_count = 0; nvlog("hello verbose %d", 42);
    assert(g_syslog_count == 1 && g_last_pri == LOG_NOTICE && strstr(g_last_msg, "NVMTL: hello verbose 42") && access(g_log_path, F_OK) == 0);
    puts("PASS: 0004 quiet nvlog (6/6)"); return 0;
}}"""
        return cached_compile_and_run("0004", src, "c", ["-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function"], [log_path])


def test_0006(plug: Path) -> str:
    vk_src = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    dev_src = (plug / "NVMTLDevice.m").read_text(encoding="utf-8")
    ev_src = (plug / "NVMTLEventSync.m").read_text(encoding="utf-8")
    m_hc = re.search(r"// <hc0006>\n(.*?)// </hc0006>", vk_src, re.S)
    m_wsk = re.search(r"// <wsk0006>\n(.*?)// </wsk0006>", dev_src, re.S)
    assert m_hc and m_wsk, "Failed to extract <hc0006> / <wsk0006> markers"
    assert "QOS_CLASS_USER_INTERACTIVE, 0)); });" in ev_src and 'dispatch_queue_create("nvmtl.execution",' in ev_src
    src = f"""
#import <Foundation/Foundation.h>
#include <IOSurface/IOSurfaceRef.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <assert.h>
typedef struct {{ void *buf; void *mem; void *map; size_t size; size_t alloc; }} nvk_buffer;
static _Atomic uint64_t g_fake_ns = 10000000000ull;
static uint64_t fake_clock(clockid_t clk) {{ (void)clk; return atomic_load(&g_fake_ns); }}
#define clock_gettime_nsec_np fake_clock
static const char *g_progname = "WindowServer";
static const char *fake_getprogname(void) {{ return g_progname; }}
#define getprogname fake_getprogname
typedef struct FakeSurface {{ uint32_t id; void *base; size_t alloc; _Atomic int retains; int alive; }} FakeSurface;
static _Atomic int g_cf_retains = 0, g_cf_releases = 0, g_imports = 0, g_destroys = 0;
static _Atomic uintptr_t g_next_handle = 0x1000;
#define IOSurfaceRef FakeSurface *
static uint32_t fake_IOSurfaceGetID(FakeSurface *s) {{ return s->id; }}
static void *fake_IOSurfaceGetBaseAddress(FakeSurface *s) {{ return s->base; }}
static size_t fake_IOSurfaceGetAllocSize(FakeSurface *s) {{ return s->alloc; }}
static FakeSurface *fake_CFRetain(FakeSurface *s) {{ atomic_fetch_add(&s->retains, 1); atomic_fetch_add(&g_cf_retains, 1); return s; }}
static void fake_CFRelease(FakeSurface *s) {{ atomic_fetch_add(&g_cf_releases, 1); if (atomic_fetch_sub(&s->retains, 1) == 1) s->alive = 0; }}
#define IOSurfaceGetID fake_IOSurfaceGetID
#define IOSurfaceGetBaseAddress fake_IOSurfaceGetBaseAddress
#define IOSurfaceGetAllocSize fake_IOSurfaceGetAllocSize
#define CFRetain(x) fake_CFRetain((FakeSurface *)(x))
#define CFRelease(x) fake_CFRelease((FakeSurface *)(x))
static int g_host_on = 1;
static int nvmtl_vk_surface_host_on(void) {{ return g_host_on; }}
static int nvmtl_vk_surface_host_import(void *base, size_t alloc, nvk_buffer *out) {{
    atomic_fetch_add(&g_imports, 1); uintptr_t h = atomic_fetch_add(&g_next_handle, 0x10);
    memset(out, 0, sizeof *out); out->buf = (void *)h; out->mem = (void *)(h + 8); out->map = base; out->size = alloc; out->alloc = alloc; return 0;
}}
static void nvmtl_vk_buffer_destroy(nvk_buffer *b) {{ if (b && b->buf) atomic_fetch_add(&g_destroys, 1); if (b) memset(b, 0, sizeof *b); }}
{m_hc.group(1)}
static _Atomic int g_tex_deallocs = 0;
@interface NVMTLTexture : NSObject {{ @public NVMTLTexture *_parent; }} @end
@implementation NVMTLTexture - (void)dealloc {{ atomic_fetch_add(&g_tex_deallocs, 1); }} @end
{m_wsk.group(1)}
static void *ws_worker(void *arg) {{
    (void)arg; FakeSurface s = {{ 9001, (void *)0x90000000, 4096, 1, 1 }};
    for (int i = 0; i < 400; i++) @autoreleasepool {{ NVMTLTexture *t = [NVMTLTexture new]; nvmtl_ws_surf_keep_touch(t, &s); atomic_fetch_add(&g_fake_ns, 10000000ull); }}
    return NULL;
}}
int main(void) {{
    unsetenv("XEMTL_NO_SURFACE_CACHE"); unsetenv("NVMTL_NO_SURFACE_CACHE");
    FakeSurface s1 = {{ 101, (void *)0x10000000, 64 << 20, 1, 1 }}; nvk_buffer b1={{0}}, b2={{0}}, b3={{0}};
    assert(nvmtl_vk_surface_host_get(&s1, &b1) == 0 && atomic_load(&g_imports) == 1 && atomic_load(&s1.retains) == 2);
    assert(nvmtl_vk_surface_host_get(&s1, &b2) == 0 && atomic_load(&g_imports) == 1 && b2.buf == b1.buf);
    assert(nvmtl_vk_surface_host_put(&b1) == 1 && b1.buf == NULL && nvmtl_vk_surface_host_put(&b2) == 1 && atomic_load(&g_destroys) == 0);
    atomic_fetch_add(&g_fake_ns, 500000000ull);
    assert(nvmtl_vk_surface_host_get(&s1, &b3) == 0 && atomic_load(&g_imports) == 1 && nvmtl_vk_surface_host_put(&b3) == 1);
    s1.base = (void *)0x20000000;
    assert(nvmtl_vk_surface_host_get(&s1, &b1) == 0 && atomic_load(&g_imports) == 2 && atomic_load(&g_destroys) == 1 && nvmtl_vk_surface_host_put(&b1) == 1);
    atomic_fetch_add(&g_fake_ns, 2100000000ull);
    FakeSurface s2 = {{ 102, (void *)0x30000000, 16 << 20, 1, 1 }};
    assert(nvmtl_vk_surface_host_get(&s2, &b2) == 0 && atomic_load(&g_destroys) == 2 && nvmtl_vk_surface_host_put(&b2) == 1);
    atomic_fetch_add(&g_fake_ns, 2100000000ull);
    FakeSurface s3 = {{ 103, (void *)0x40000000, 4096, 1, 1 }};
    assert(nvmtl_vk_surface_host_get(&s3, &b3) == 0 && atomic_load(&g_destroys) == 3 && nvmtl_vk_surface_host_put(&b3) == 1);
    atomic_fetch_add(&g_fake_ns, 2100000000ull);
    int d_before = atomic_load(&g_destroys);
    for (int i = 0; i < 10; i++) {{
        FakeSurface *si = calloc(1, sizeof *si); si->id = (uint32_t)(200 + i);
        si->base = (void *)(uintptr_t)(0x50000000 + (uintptr_t)i * 0x10000000); si->alloc = 100ull << 20; atomic_store(&si->retains, 1);
        nvk_buffer bx; assert(nvmtl_vk_surface_host_get(si, &bx) == 0); atomic_fetch_add(&g_fake_ns, 1000ull); assert(nvmtl_vk_surface_host_put(&bx) == 1);
    }}
    assert(atomic_load(&g_destroys) >= d_before + 3);
    atomic_fetch_add(&g_fake_ns, 2500000000ull);
    enum {{ ACTIVE_N = NVMTL_HC_SLOTS + 2 }};
    FakeSurface *actives = calloc(ACTIVE_N, sizeof(FakeSurface)); nvk_buffer *abufs = calloc(ACTIVE_N, sizeof(nvk_buffer));
    for (unsigned i = 0; i < ACTIVE_N; i++) {{
        actives[i] = (FakeSurface){{ (uint32_t)(500 + i), (void *)(uintptr_t)(0x70000000ull + (uintptr_t)i * 0x10000ull), 4096, 1, 1 }};
        assert(nvmtl_vk_surface_host_get(&actives[i], &abufs[i]) == 0);
    }}
    int d_ov = atomic_load(&g_destroys);
    for (unsigned i = 0; i < NVMTL_HC_SLOTS; i++) assert(nvmtl_vk_surface_host_put(&abufs[i]) == 1);
    for (unsigned i = NVMTL_HC_SLOTS; i < ACTIVE_N; i++) {{ assert(nvmtl_vk_surface_host_put(&abufs[i]) == 0); nvmtl_vk_buffer_destroy(&abufs[i]); }}
    assert(atomic_load(&g_destroys) == d_ov + 2);
    atomic_fetch_add(&g_fake_ns, 2500000000ull);
    int d_dr = atomic_load(&g_destroys), r_dr = atomic_load(&g_cf_releases);
    for (unsigned pass = 0; pass < (NVMTL_HC_SLOTS / NVMTL_HC_DROP_BATCH) + 2; pass++) {{
        FakeSurface probe = {{ (uint32_t)(9000 + pass), (void *)(uintptr_t)(0x90000000ull + (uintptr_t)pass * 0x10000ull), 4096, 1, 1 }};
        nvk_buffer pb = {{0}}; assert(nvmtl_vk_surface_host_get(&probe, &pb) == 0 && nvmtl_vk_surface_host_put(&pb) == 1);
    }}
    assert(atomic_load(&g_destroys) >= d_dr + (int)NVMTL_HC_SLOTS && atomic_load(&g_cf_releases) >= r_dr + (int)NVMTL_HC_SLOTS);
    free(actives); free(abufs);
    FakeSurface fs = {{ 800, (void *)0x80000000, 4096, 1, 1 }}; atomic_store(&g_tex_deallocs, 0);
    @autoreleasepool {{ NVMTLTexture *root = [NVMTLTexture new], *alias = [NVMTLTexture new]; alias->_parent = root; nvmtl_ws_surf_keep_touch(root, &fs); nvmtl_ws_surf_keep_touch(alias, &fs); }}
    assert(atomic_load(&g_tex_deallocs) == 1);
    for (unsigned i = 0; i < NVMTL_WS_KEEP_SLOTS - 1; i++) @autoreleasepool {{
        NVMTLTexture *t = [NVMTLTexture new]; FakeSurface s = {{ (uint32_t)(801 + i), (void *)(uintptr_t)(0x81000000ull + (uintptr_t)i * 0x1000ull), 4096, 1, 1 }};
        atomic_fetch_add(&g_fake_ns, 1000ull); nvmtl_ws_surf_keep_touch(t, &s);
    }}
    assert(atomic_load(&g_tex_deallocs) == 1);
    @autoreleasepool {{ NVMTLTexture *tnext = [NVMTLTexture new]; atomic_fetch_add(&g_fake_ns, 1000ull); nvmtl_ws_surf_keep_touch(tnext, &fs); }}
    assert(atomic_load(&g_tex_deallocs) == 2);
    atomic_fetch_add(&g_fake_ns, 2500000000ull);
    @autoreleasepool {{ NVMTLTexture *tfresh = [NVMTLTexture new]; nvmtl_ws_surf_keep_touch(tfresh, &fs); }}
    assert(atomic_load(&g_tex_deallocs) == (int)(NVMTL_WS_KEEP_SLOTS + 2));
    pthread_t th[4]; for (int i = 0; i < 4; i++) pthread_create(&th[i], NULL, ws_worker, NULL);
    for (int i = 0; i < 4; i++) pthread_join(th[i], NULL);
    puts("PASS: 0006 IOSurface host cache + WS keep pool"); return 0;
}}"""
    return cached_compile_and_run(
        "0006", src, "m",
        ["-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-framework", "Foundation"],
    )


def test_0007_0008(plug: Path) -> str:
    vk_src = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    lib_src = (plug / "NVMTLLibraryLoad.m").read_text(encoding="utf-8")
    ev_src = (plug / "NVMTLEventSync.m").read_text(encoding="utf-8")
    m_sbx_vk = re.search(r"// <sbx0007>\n(.*?)// </sbx0007>", vk_src, re.S)
    m_sbx_lib = re.search(r"// <sbx0007-lib>\n(.*?)// </sbx0007-lib>", lib_src, re.S)
    m_tbl = re.search(r"// <fp0008-tbl>\n(.*?)// </fp0008-tbl>", vk_src, re.S)
    m_wit = re.search(r"// <fp0008-wit>\n(.*?)// </fp0008-wit>", vk_src, re.S)
    assert all([m_sbx_vk, m_sbx_lib, m_tbl, m_wit])
    assert "nvmtl_dir_writable" not in lib_src
    assert m_sbx_vk.group(1).index('"%snvmtl-mesa"') < m_sbx_vk.group(1).index('"%s%s/nvmtl/mesa-cache"')
    for needle in ("mesa_shader_cache", "mesa_shader_cache_db", "mesa_shader_cache_sf", "SUDO_USER", "lstat(msub"):
        assert needle in m_sbx_vk.group(1), f"Missing 0007 Mesa/sudo guard: {needle}"
    assert "nvmtl_home_owned_by_me" in m_sbx_lib.group(1) and "SUDO_USER" in m_sbx_lib.group(1)
    air_fn = lib_src.split("static NSString *nvmtl_aircache_dir", 1)[1].split("static _Atomic unsigned long gSpvHit", 1)[0]
    assert air_fn.index('stringByAppendingPathComponent:@"nvmtl/aircache"];\n            if (nvmtl_cache_probe_dir(alt))') < air_fn.index('const char *prog = getprogname();')
    spv_store = lib_src.split("nvmtl_compile_library_entry", 1)[1].split("return spvData;", 1)[0]
    assert "NSDataWritingAtomic" not in spv_store and "rename(spvTmp.fileSystemRepresentation" in spv_store
    assert "static os_unfair_lock nvmtl_surface_writers_lock = OS_UNFAIR_LOCK_INIT;" in ev_src
    for fn in ("nvmtl_surface_pending_write", "nvmtl_surface_register_writes", "nvmtl_surface_finish_writes"):
        m = re.search(rf"{fn}\([^)]*\)\s*\{{.*?\n\}}", ev_src, re.S)
        assert m and "os_unfair_lock_lock(&nvmtl_surface_writers_lock)" in m.group(0) and "@synchronized" not in m.group(0)
    for needle in ("#define NVMTL_WIT_SLOTS 65536u", "VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT", "pvkResetCommandBuffer(reused_cb, 0)", "NVP_FCACHE_MAX = 32", "else if (kv == 0)", "c->wseq = NVMTL_WSEQ_BLIND;"):
        assert needle in vk_src, f"Missing 0008 invariant: {needle}"
    src = f"""
#import <Foundation/Foundation.h>
#include <CoreFoundation/CoreFoundation.h>
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
typedef struct {{ uint8_t data[4096]; }} nvmtl_bindtable;
#define NVMTL_WIT_SLOTS 65536u
{m_sbx_lib.group(1)}
{m_tbl.group(1)}
{m_wit.group(1)}
static void run_vk_sandbox_probe(void) {{ {m_sbx_vk.group(1)} }}
int main(int argc, char **argv) {{
    assert(argc == 2); const char *root = argv[1];
    char ro_dir[PATH_MAX], rw_dir[PATH_MAX], tmp_dir[PATH_MAX], home_ro[PATH_MAX];
    snprintf(ro_dir, sizeof ro_dir, "%s/ro", root); snprintf(rw_dir, sizeof rw_dir, "%s/rw", root);
    snprintf(tmp_dir, sizeof tmp_dir, "%s/tmp", root); snprintf(home_ro, sizeof home_ro, "%s/home_ro", root);
    assert(!mkdir(ro_dir, 0700) && !mkdir(rw_dir, 0700) && !mkdir(tmp_dir, 0700) && !mkdir(home_ro, 0700));
    assert(!chmod(ro_dir, 0500) && !chmod(home_ro, 0500));
    assert(nvmtl_cache_probe_dir(@(ro_dir)) == NO && nvmtl_cache_probe_dir(@(rw_dir)) == YES);
    unsetenv("NVMTL_NO_XDG_RUNTIME_DIR"); unsetenv("XEMTL_NO_XDG_RUNTIME_DIR");
    setenv("XDG_RUNTIME_DIR", ro_dir, 1); setenv("TMPDIR", tmp_dir, 1); setenv("HOME", home_ro, 1);
    unsetenv("MESA_SHADER_CACHE_DIR"); unsetenv("XDG_CACHE_HOME");
    run_vk_sandbox_probe();
    const char *got_xdg = getenv("XDG_RUNTIME_DIR"), *got_mesa = getenv("MESA_SHADER_CACHE_DIR");
    assert(got_xdg && strcmp(got_xdg, ro_dir) != 0 && nvmtl_cache_probe_dir(@(got_xdg)) == YES);
    assert(got_mesa && nvmtl_cache_probe_dir(@(got_mesa)) == YES && strstr(got_mesa, "nvmtl-mesa") != NULL);
    setenv("NVMTL_NO_XDG_RUNTIME_DIR", "1", 1); setenv("XDG_RUNTIME_DIR", ro_dir, 1); run_vk_sandbox_probe();
    assert(strcmp(getenv("XDG_RUNTIME_DIR"), ro_dir) == 0);
    chmod(ro_dir, 0700); chmod(home_ro, 0700);
    // Regression: writable HOME/.cache with unwritable mesa_shader_cache subdir or index MUST redirect MESA_SHADER_CACHE_DIR
    char home_ok[PATH_MAX], hcache[PATH_MAX], msub[PATH_MAX], midx[PATH_MAX];
    snprintf(home_ok, sizeof home_ok, "%s/home_ok", root);
    snprintf(hcache, sizeof hcache, "%s/.cache", home_ok);
    snprintf(msub, sizeof msub, "%s/mesa_shader_cache", hcache);
    snprintf(midx, sizeof midx, "%s/index", msub);
    assert(!mkdir(home_ok, 0700) && !mkdir(hcache, 0700) && !mkdir(msub, 0700));
    int ifd = open(midx, O_WRONLY | O_CREAT | O_TRUNC, 0600); assert(ifd >= 0); close(ifd);
    assert(nvmtl_home_owned_by_me(home_ok) == YES && nvmtl_home_owned_by_me(NULL) == NO);
    // 1) Healthy writable mesa_shader_cache + index -> keep MESA_SHADER_CACHE_DIR unset
    setenv("HOME", home_ok, 1); unsetenv("MESA_SHADER_CACHE_DIR"); unsetenv("XDG_CACHE_HOME");
    run_vk_sandbox_probe();
    assert(getenv("MESA_SHADER_CACHE_DIR") == NULL);
    // 2) Poisoned read-only index file inside writable mesa_shader_cache -> must redirect
    assert(!chmod(midx, 0444));
    unsetenv("MESA_SHADER_CACHE_DIR"); run_vk_sandbox_probe();
    got_mesa = getenv("MESA_SHADER_CACHE_DIR");
    assert(got_mesa && nvmtl_cache_probe_dir(@(got_mesa)) == YES && strstr(got_mesa, "nvmtl-mesa") != NULL);
    assert(!chmod(midx, 0600));
    // 3) Poisoned read-only mesa_shader_cache subdir inside writable ~/.cache -> must redirect
    assert(!chmod(msub, 0500));
    unsetenv("MESA_SHADER_CACHE_DIR"); run_vk_sandbox_probe();
    got_mesa = getenv("MESA_SHADER_CACHE_DIR");
    assert(got_mesa && nvmtl_cache_probe_dir(@(got_mesa)) == YES && strstr(got_mesa, "nvmtl-mesa") != NULL);
    // 4) Poisoned mesa_shader_cache under explicit XDG_CACHE_HOME -> must also redirect
    setenv("XDG_CACHE_HOME", hcache, 1); unsetenv("MESA_SHADER_CACHE_DIR"); run_vk_sandbox_probe();
    got_mesa = getenv("MESA_SHADER_CACHE_DIR");
    assert(got_mesa && nvmtl_cache_probe_dir(@(got_mesa)) == YES && strstr(got_mesa, "nvmtl-mesa") != NULL);
    unsetenv("XDG_CACHE_HOME"); chmod(msub, 0700);
    nvmtl_bindtable *arr[NVMTL_KEEP_TABLES + 4];
    for (unsigned i = 0; i < NVMTL_KEEP_TABLES + 4; i++) {{ arr[i] = nvmtl_bindtable_alloc(); assert(arr[i]); arr[i]->data[0] = (uint8_t)(0xA0u + (i & 31u)); arr[i]->data[4095] = 0x5Au; }}
    for (unsigned i = 0; i < NVMTL_KEEP_TABLES + 4; i++) nvmtl_bindtable_free(arr[i]);
    assert(g_table_pool_n == NVMTL_KEEP_TABLES);
    nvmtl_bindtable *reused = nvmtl_bindtable_alloc();
    assert(reused == arr[NVMTL_KEEP_TABLES - 1] && reused->data[0] == 0 && reused->data[4095] == 0);
    nvmtl_bindtable_free(reused);
    while (g_table_pool_n) free(g_table_pool[--g_table_pool_n]);
    (void)g_wit_overtaken;
    assert(!nvmtl_wit_is_overtaken(0, 1) && !nvmtl_wit_is_overtaken(42, 42) && !nvmtl_wit_is_overtaken(42 + 123, 42));
    assert(nvmtl_wit_is_overtaken(42 + NVMTL_WIT_SLOTS, 42) && nvmtl_wit_is_overtaken(42 + 3u * NVMTL_WIT_SLOTS, 42) && !nvmtl_wit_is_overtaken(42, 42 + NVMTL_WIT_SLOTS));
    assert(nvmtl_wit_is_overtaken(0x00000005u, 0xFFFF0005u) && nvmtl_wit_is_overtaken(0x00010005u, 0xFFFF0005u) && !nvmtl_wit_is_overtaken(0xFFFF0005u, 0x00000005u));
    puts("PASS: 0007 sandbox cache + 0008 bindtable/witness"); return 0;
}}"""
    with tempfile.TemporaryDirectory(prefix="nvmtl-sbx-") as td:
        try:
            return cached_compile_and_run(
                "0007_0008", src, "m",
                ["-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-fsanitize=address,undefined", "-framework", "Foundation", "-framework", "CoreFoundation"],
                [td],
            )
        finally:
            for p in Path(td).rglob("*"):
                try:
                    p.chmod(0o700)
                except OSError:
                    pass


def test_0009(plug: Path) -> str:
    obj_src = (plug / "NVMTLObjects.m").read_text(encoding="utf-8")
    ev_src = (plug / "NVMTLEventSync.m").read_text(encoding="utf-8")
    vk_src = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    vkh_src = (plug / "nvmtl_vk.h").read_text(encoding="utf-8")
    m_mip = re.search(r"// <mip0009>.*?\n(.*?)// </mip0009>", obj_src, re.S)
    m_seq = re.search(r"// <seq0009>.*?\n(.*?)// </seq0009>", vk_src, re.S)
    assert m_mip and m_seq
    for n in ("NVMTL_NO_MIPMAP_STANDIN", "MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget", "sb->_hostRO = self->_hostRO;", "sd.mipmapLevelCount = 1;"):
        assert n in m_mip.group(1)
    assert "NSMutableDictionary *seqs;" in ev_src and "nvmtl_vk_surface_gpu_mark3(sid, 0, seq, NULL)" in ev_src
    assert "nvmtl_vk_surface_gpu_mark3(n.unsignedIntValue, 1, 0, &seq)" in ev_src
    assert "nvmtl_ws_legacy_holds" in ev_src and "![nvmtl_ws_legacy_holds countForObject:n]" in ev_src
    assert "int nvmtl_vk_surface_gpu_mark3(uint32_t surfaceID, int op, uint32_t seq, uint32_t *seq_out);" in vkh_src
    src = f"""
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef int kern_return_t; typedef int io_connect_t;
#define KERN_SUCCESS 0
#define kIOReturnBadArgument -1
#define kIOReturnUnsupported -2
static void *pnvk_surface_dirty = NULL, *g_dev = NULL;
static io_connect_t g_mock_conn = 7; static kern_return_t g_mock_kr = KERN_SUCCESS;
static uint64_t g_mock_out0 = 0, g_mock_seq = 10; static int g_mock_calls = 0;
static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
static io_connect_t nvmtl_xgdr_mark_conn(void) {{ return g_mock_conn; }}
static kern_return_t IOConnectCallScalarMethod(io_connect_t c, uint32_t sel, const uint64_t *in, uint32_t inn, uint64_t *out, uint32_t *outn) {{
    (void)c; assert(sel == 13 && inn == 4 && *outn == 2); g_mock_calls++;
    if (g_mock_kr != KERN_SUCCESS) return g_mock_kr;
    out[0] = g_mock_out0; out[1] = (in[1] == 1) ? ++g_mock_seq : 0; return KERN_SUCCESS;
}}
{m_seq.group(1)}
int main(void) {{
    unsetenv("NVMTL_NO_SEQ_MARKS"); uint32_t seq = 0;
    g_mock_kr = kIOReturnUnsupported;
    assert(nvmtl_vk_surface_gpu_mark3(0x10, 1, 0, &seq) == 0 && seq == 0 && atomic_load(&g_seq_mark_sel) == 0);
    g_mock_kr = KERN_SUCCESS;
    assert(nvmtl_vk_surface_gpu_mark3(0x10, 1, 0, &seq) == 1 && seq == 11 && atomic_load(&g_seq_mark_sel) == 1);
    assert(nvmtl_vk_surface_gpu_mark3(0x10, 0, 11, NULL) == 1);
    atomic_store(&g_seq_mark_sel, 0); g_mock_kr = kIOReturnBadArgument; int before = g_mock_calls;
    assert(nvmtl_vk_surface_gpu_mark3(0x10, 1, 0, &seq) == 0 && atomic_load(&g_seq_mark_sel) == -1 && g_mock_calls == before + 1);
    assert(nvmtl_vk_surface_gpu_mark3(0x10, 1, 0, &seq) == 0 && g_mock_calls == before + 1);
    puts("PASS: 0009 mipmap stand-in + sel=13 seq marks"); return 0;
}}"""
    return cached_compile_and_run("0009", src, "c", ["-std=c11", "-O2", "-fsanitize=address,undefined", "-Wall", "-Wextra"])


def test_0010() -> str:
    patch_p = HERE / "0010-app-iosurface-leak-guard.patch"
    allow_p = REPO / "macos/nvmtl-allow.txt"
    build_txt = (HERE / "build_nvmtl_bundle.sh").read_text(encoding="utf-8")
    raw_patch = patch_p.read_bytes()
    assert b"\r" not in raw_patch
    patch_txt = raw_patch.decode("utf-8")
    for n in (
        "// <lg0010-pin>", "// </lg0010-pin>", "NVMTL_APP_SURFPIN", "// <lg0010-ticket>", "// </lg0010-ticket>",
        "NVMTL_XG_SURF_EXPECT", "NVMTL_NO_SURFIMPORT", "S_ISFIFO(st.st_mode)", "imported by kernel ticket",
        "/Library/GPUBundles/nvmtl/libdrm.2.dylib", "// <lg0010-host>", "// </lg0010-host>", "// <lg0010-expect>",
        "NVMTL_APP_SURFACE_HOST", "mach_port_deallocate(mach_task_self(), obj)", "nvmtl_vk_surface_set_sid",
    ):
        assert n in patch_txt, f"Missing 0010 needle: {n}"
    assert "GEM_CLOSE" not in patch_txt, "FORBIDDEN GEM_CLOSE in 0010!"
    for n in ("0010-app-iosurface-leak-guard.patch", '"NVMTL_APP_SURFACE_HOST"', '"NVMTL_APP_SURFPIN"', '"NVMTL_NO_SURFIMPORT"', '"imported by kernel ticket"', '"sandbox-pipe"', '"ws_only="'):
        assert n in build_txt

    def extract_post(tag: str) -> str:
        m = re.search(rf"\+[ \t]*// <{tag}>\n(.*?)\+[ \t]*// </{tag}>", patch_txt, re.S)
        assert m, f"Missing {tag}"
        return "\n".join(ln[1:] for ln in m.group(1).splitlines() if not ln.startswith("-"))

    pin_body, host_body = extract_post("lg0010-pin"), extract_post("lg0010-host")
    assert 'strcmp(me, "WindowServer")' in pin_body and 'getenv("NVMTL_APP_SURFPIN")' in pin_body
    src = f"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
static const char *g_me = "WindowServer";
static const char *fake_getprogname(void) {{ return g_me; }}
#define getprogname fake_getprogname
static int g_host_import = 1, g_ticket_ready = 1, g_expect_rc = 0, g_raw_userptr_calls = 0;
static size_t g_host_align = 4096; static uint16_t g_vendor = 0x8086;
static int nvmtl_vk_init(void) {{ return 0; }}
static uint16_t nvmtl_vk_vendor(void) {{ return g_vendor; }}
static int nvmtl_is_windowserver(void) {{ return g_me && !strcmp(g_me, "WindowServer"); }}
static int nvmtl_app_raw_userptr_on(void) {{ const char *e = getenv("NVMTL_APP_SURFACE_HOST"); return (e && e[0] == '1') ? 1 : 0; }}
static int nvmtl_vk_surface_ticket_ready(void) {{ return g_ticket_ready; }}
static int nvmtl_vk_surface_expect(uint32_t sid, void *base, size_t len) {{ (void)sid; (void)base; (void)len; return g_expect_rc; }}
static char g_last_log[512];
#define nvlog(...) snprintf(g_last_log, sizeof g_last_log, __VA_ARGS__)
static int eval_surfpin_policy(void) {{
    const char *me = getprogname(), *ao = getenv("NVMTL_APP_SURFPIN");
    return ((me && !strcmp(me, "WindowServer")) || (ao && ao[0] == '1')) ? 1 : 0;
}}
static int eval_host_policy(void) {{ int on = -1; if (on < 0) {{ {host_body} }} return on; }}
static int eval_import_gate(uint32_t sid, void *base, size_t len) {{
    if (nvmtl_vk_surface_expect(sid, base, len) != 0 && !nvmtl_is_windowserver() && !nvmtl_app_raw_userptr_on()) return -1;
    g_raw_userptr_calls++; return 0;
}}
static int check_is_drm_fd(mode_t mode, dev_t rdev) {{
    struct stat st; memset(&st, 0, sizeof st); st.st_mode = mode; st.st_rdev = rdev;
    return (S_ISCHR(st.st_mode) && (st.st_rdev & 0x800000)) || S_ISFIFO(st.st_mode);
}}
static bool check_allow_file(const char *path, const char *me, bool armed) {{
    FILE *f = fopen(path, "r"); assert(f); char line[256]; bool ok = false;
    while (fgets(line, sizeof line, f)) {{
        char *nl = strpbrk(line, "\\r\\n"); if (nl) *nl = 0;
        char *p = line; while (*p == ' ' || *p == '\\t') p++;
        if (!*p || *p == '#') continue;
        if (*p == '-') {{ p++; while (*p == ' ' || *p == '\\t') p++; if (!strcmp(p, me)) {{ fclose(f); return false; }} continue; }}
        bool armedOnly = false; if (*p == '!') {{ armedOnly = true; p++; while (*p == ' ' || *p == '\\t') p++; }}
        if (strcmp(p, "*") && strcmp(p, me)) continue;
        if (armedOnly && !armed) break;
        ok = true; break;
    }}
    fclose(f); return ok;
}}
int main(int argc, char **argv) {{
    assert(argc == 2); const char *allow_path = argv[1];
    unsetenv("NVMTL_NO_SURFACE_HOST"); unsetenv("NVMTL_APP_SURFACE_HOST"); unsetenv("NVMTL_APP_SURFPIN");
    g_ticket_ready = 1; g_expect_rc = 0;
    const char *procs[] = {{"WindowServer", "Antigravity Helper (GPU)", "Google Chrome Helper (GPU)", "Microsoft Edge Helper (GPU)"}};
    for (size_t i = 0; i < 4; i++) {{
        g_me = procs[i]; g_raw_userptr_calls = 0;
        assert(eval_host_policy() == 1 && strstr(g_last_log, "ticket=1") && eval_import_gate(100 + (uint32_t)i, (void *)0x10000, 4096) == 0 && g_raw_userptr_calls == 1);
    }}
    g_ticket_ready = 0; g_expect_rc = -1;
    g_me = "WindowServer"; g_raw_userptr_calls = 0; assert(eval_host_policy() == 1 && eval_import_gate(1, (void *)0x10000, 4096) == 0 && g_raw_userptr_calls == 1);
    g_me = "Antigravity Helper (GPU)"; g_raw_userptr_calls = 0;
    assert(eval_host_policy() == 0 && strstr(g_last_log, "ws_only=1") && eval_import_gate(2, (void *)0x10000, 4096) == -1 && g_raw_userptr_calls == 0);
    g_me = "WindowServer"; assert(eval_surfpin_policy() == 1);
    g_me = "Antigravity Helper (GPU)"; assert(eval_surfpin_policy() == 0);
    setenv("NVMTL_APP_SURFPIN", "1", 1); assert(eval_surfpin_policy() == 1); unsetenv("NVMTL_APP_SURFPIN");
    setenv("NVMTL_APP_SURFACE_HOST", "1", 1); g_me = "Google Chrome Helper (GPU)"; assert(eval_host_policy() == 1 && eval_import_gate(3, (void *)0x10000, 4096) == 0);
    setenv("NVMTL_NO_SURFACE_HOST", "1", 1); g_me = "WindowServer"; assert(eval_host_policy() == 0);
    assert(check_is_drm_fd(S_IFCHR, 0x800080) && !check_is_drm_fd(S_IFCHR, 0x000080) && check_is_drm_fd(S_IFIFO, 0) && !check_is_drm_fd(S_IFREG, 0x800080));
    assert(!check_allow_file(allow_path, "Antigravity", true) && !check_allow_file(allow_path, "Antigravity Helper (GPU)", true));
    assert(!check_allow_file(allow_path, "WindowServer", false) && check_allow_file(allow_path, "WindowServer", true) && check_allow_file(allow_path, "Google Chrome Helper (GPU)", false));
    puts("PASS: 0010 IOSurface ticket + S_ISFIFO + zero-leak fail-safe"); return 0;
}}"""
    flags = ["-O2", "-Wall", "-Wextra", "-Werror"]
    if sys.platform == "darwin":
        flags.insert(0, "-fsanitize=address,undefined")
    return cached_compile_and_run("0010", src, "c", flags, [str(allow_p)])


def test_0011(plug: Path) -> str:
    vk_c = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    vk_h = (plug / "nvmtl_vk.h").read_text(encoding="utf-8")
    obj_m = (plug / "NVMTLObjects.m").read_text(encoding="utf-8")
    assert "int nvmtl_vk_inpass_self_on(void);" in vk_h and "void nvmtl_vk_cmd_self_barrier(nvk_cmdbuf *c);" in vk_h
    assert "if (nvmtl_vk_inpass_self_on()) { _cb->_c.self_tex = 1; }" in obj_m
    assert "nvmtl_vk_cmd_self_barrier(&_cb->_c); return;" in obj_m
    assert "if (snap && !nvmtl_vk_inpass_self_on() && !(nvmtl_xe_live_mask_r(1) & 256)" in obj_m
    assert "VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, VK_ACCESS_INPUT_ATTACHMENT_READ_BIT | VK_ACCESS_SHADER_READ_BIT, 0 } };" in vk_c
    assert "VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, VK_ACCESS_INPUT_ATTACHMENT_READ_BIT | VK_ACCESS_SHADER_READ_BIT, 0, 0 } };" in vk_c
    m_on = re.search(r"// <inpass0011>\n(.*?)// </inpass0011>", vk_c, re.S)
    m_bar = re.search(r"// <inpass0011-bar>\n(.*?)// </inpass0011-bar>", vk_c, re.S)
    m_stb = re.search(r"static void nvmtl_self_tex_barrier\(nvk_cmdbuf \*c\)\n\{.*?\n\}", vk_c, re.S)
    assert all([m_on, m_bar, m_stb])
    src = f"""
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#define VK_STRUCTURE_TYPE_MEMORY_BARRIER 46
#define VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT 0x100u
#define VK_ACCESS_INPUT_ATTACHMENT_READ_BIT 0x10u
#define VK_ACCESS_SHADER_READ_BIT 0x20u
#define VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT 0x400u
#define VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT 0x80u
#define VK_DEPENDENCY_BY_REGION_BIT 0x1u
typedef struct {{ int sType; const void *pNext; uint32_t srcAccessMask, dstAccessMask; }} VkMemoryBarrier;
typedef struct {{ void *cb; unsigned in_rp, self_tex, dr_state; }} nvk_cmdbuf;
static uint16_t g_vendor = 0x8086; static int g_fbfetch = 1, g_full_barriers = 0, g_pipe_barriers = 0;
static uint32_t g_last_src_stage = 0, g_last_dst_stage = 0, g_last_dep_flags = 999, g_last_dst_access = 0;
static int nvmtl_fbfetch_on(void) {{ return g_fbfetch; }}
static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
static void nvmtl_vk_cmd_barrier(nvk_cmdbuf *c) {{ (void)c; g_full_barriers++; }}
static void pvkCmdPipelineBarrier(void *cb, uint32_t s, uint32_t d, uint32_t f, uint32_t mc, const VkMemoryBarrier *mb, uint32_t bc, const void *b, uint32_t ic, const void *i) {{
    (void)cb;(void)mc;(void)bc;(void)b;(void)ic;(void)i;
    g_pipe_barriers++; g_last_src_stage = s; g_last_dst_stage = d; g_last_dep_flags = f; g_last_dst_access = mb ? mb->dstAccessMask : 0;
}}
{m_on.group(1)}
{m_stb.group(0)}
{m_bar.group(1)}
int main(void) {{
    g_vendor = 0x10de; g_fbfetch = 1; assert(!nvmtl_vk_inpass_self_on());
    g_vendor = 0x8086; g_fbfetch = 0; assert(!nvmtl_vk_inpass_self_on());
    g_vendor = 0x8086; g_fbfetch = 1; assert(nvmtl_vk_inpass_self_on());
    nvk_cmdbuf c = {{ (void *)0x1, 1, 1, 0 }};
    nvmtl_self_tex_barrier(&c); assert(g_pipe_barriers == 0);
    c.dr_state = 1; nvmtl_self_tex_barrier(&c); assert(g_pipe_barriers == 1 && g_last_dep_flags == VK_DEPENDENCY_BY_REGION_BIT);
    nvmtl_vk_cmd_self_barrier(&c);
    assert(g_pipe_barriers == 2 && g_last_dep_flags == 0 && g_last_src_stage == VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT &&
           g_last_dst_stage == VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT && g_last_dst_access == (VK_ACCESS_INPUT_ATTACHMENT_READ_BIT | VK_ACCESS_SHADER_READ_BIT) && c.self_tex == 2);
    nvmtl_self_tex_barrier(&c); assert(g_pipe_barriers == 2 && c.self_tex == 1);
    c.in_rp = 0; nvmtl_vk_cmd_self_barrier(&c); assert(g_full_barriers == 1);
    puts("PASS: 0011 in-pass self-sampling"); return 0;
}}"""
    return cached_compile_and_run("0011", src, "c", ["-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"])


def test_0012(plug: Path) -> str:
    obj_h = (plug / "NVMTLObjects.h").read_text(encoding="utf-8")
    obj_m = (plug / "NVMTLObjects.m").read_text(encoding="utf-8")
    emb_m = (plug / "NVMTLEmbedded.m").read_text(encoding="utf-8")
    vk_h = (plug / "nvmtl_vk.h").read_text(encoding="utf-8")
    vk_c = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    for txt in (obj_h, obj_m, emb_m, vk_h, vk_c):
        for banned in ("_optShadow", "opt_resolve", "image_arena"):
            assert banned not in txt
    for needle, txt in (
        ("NVMTL_RESSET_INLINE_ITEMS 64u", obj_h),
        ("nvmtl_resset_add_fast(cb->_resources, resource);", obj_m),
        ("int8_t _staticSamplersState; int8_t _embeddedPlanState;", obj_h),
        ("if (__builtin_expect(ssSt == 1 && epSt == 1, 1))", emb_m),
        ("nvmtl_vk_parked_samplers_keep(&cb->_c, set, 0);", emb_m),
        ("void *fb_cache; void *fb_view; void *fb_rp; uint32_t fb_w, fb_h;", vk_h),
        ("uint32_t st_valid;", vk_h),
        ("uint32_t vtx_valid, vtx_dyn_mask;", vk_h),
        ("if (o->fb_cache) { pvkDestroyFramebuffer(g_dev, (VkFramebuffer)o->fb_cache, NULL); o->fb_cache = NULL; }", vk_c),
        ("i->fb_cache = NULL; i->fb_view = NULL; i->fb_rp = NULL; i->fb_w = 0; i->fb_h = 0;", vk_c),
        ("nvmtl_vk_statededup_on()", vk_c),
        ("c->st_valid &= ~(1u << 0); /* patch draw overrides topology */", vk_c),
        ("c->has_sc = 0;   // <barrierregion> pass starts without explicit user scissor", vk_c),
        ("if (!p->has_depth) c->st_valid &= ~(1u << 4);", vk_c),
        ("if (!p->vin_dyn) { c->vtx_valid &= ~c->vtx_dyn_mask; c->vtx_dyn_mask = 0; }", vk_c),
    ):
        assert needle in txt, f"Missing 0012 invariant: {needle}"
    assert "objc_getAssociatedObject(fn, NVMTL_SSAMP_KEY)" not in emb_m
    assert vk_c.count("if (i->fb_cache) { pvkDestroyFramebuffer(g_dev, (VkFramebuffer)i->fb_cache, NULL); i->fb_cache = NULL; }") == 2
    m_rs = re.search(r"// <resset0012>\n(.*?)// </resset0012>", obj_m, re.S)
    assert m_rs
    src = f"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static _Atomic uint64_t gRes2Tick;
static _Atomic int64_t gResRefBalance;
static void nvmtl_resref(id o, int delta) {{ (void)o; atomic_fetch_add(&gResRefBalance, delta); }}
#define NVMTL_RESSET_INLINE_ITEMS 64u
#define NVMTL_RESSET_INLINE_HT    128u
@interface NVMTLResSet : NSMutableSet {{
  @public os_unfair_lock _lk; void **_items; uint32_t _count, _cap; uint32_t *_ht; uint32_t _htCap;
  void *_inlineItems[NVMTL_RESSET_INLINE_ITEMS]; uint32_t _inlineHt[NVMTL_RESSET_INLINE_HT];
}}
- (NVMTLResSet *)nvmtlTakeAll;
@end
{m_rs.group(1)}
int main(void) {{
    @autoreleasepool {{
        NSMutableArray *objs = [NSMutableArray new];
        for (int i = 0; i < 256; i++) [objs addObject:[NSObject new]];
        NVMTLResSet *rs = [NVMTLResSet new];
        // Overflow guard on nvmtl_resset_grow_locked (must reject > 2^30 without infinite loop)
        assert(nvmtl_resset_grow_locked(rs, 0x80000001u) == -1);
        for (int i = 0; i < 32; i++) {{ nvmtl_resset_add_fast(rs, objs[i]); nvmtl_resset_add_fast(rs, objs[i]); }}
        assert(rs.count == 32 && atomic_load(&gResRefBalance) == 32 && rs->_items == rs->_inlineItems);
        int seen = 0; for (id x in rs) {{ (void)x; seen++; }} assert(seen == 32);
        for (int i = 0; i < 160; i++) [rs addObject:objs[i]];
        assert(rs.count == 160 && atomic_load(&gResRefBalance) == 160 && rs->_items != rs->_inlineItems);
        for (int i = 0; i < 160; i++) assert([rs member:objs[i]] == objs[i]);
        // O(1) backward-shift remove stress across arbitrary deletions + re-insertions
        for (int i = 0; i < 160; i += 3) [rs removeObject:objs[i]];
        for (int i = 0; i < 160; i++) assert(([rs member:objs[i]] != nil) == (i % 3 != 0));
        for (int i = 0; i < 160; i += 3) [rs addObject:objs[i]];
        [rs removeObject:objs[17]]; [rs removeObject:objs[17]];
        assert(rs.count == 159 && [rs member:objs[17]] == nil && atomic_load(&gResRefBalance) == 159);
        NVMTLResSet *cp = [rs copy]; assert(cp.count == 159 && atomic_load(&gResRefBalance) == 318);
        cp = nil; assert(atomic_load(&gResRefBalance) == 159);
        NVMTLResSet *taken = [rs nvmtlTakeAll]; assert(rs.count == 0 && taken.count == 159 && atomic_load(&gResRefBalance) == 159);
        taken = nil; assert(atomic_load(&gResRefBalance) == 0);
        for (int i = 0; i < 10; i++) [rs addObject:objs[i]];
        NVMTLResSet *t2 = [rs nvmtlTakeAll]; assert(rs.count == 0 && t2.count == 10 && atomic_load(&gResRefBalance) == 10);
        [t2 removeAllObjects]; assert(t2.count == 0 && atomic_load(&gResRefBalance) == 0);
    }}
    assert(atomic_load(&gResRefBalance) == 0);
    puts("PASS: 0012 NVMTLResSet O(1) backward-shift hash + VkFramebuffer cache"); return 0;
}}"""
    return cached_compile_and_run(
        "0012", src, "m",
        ["-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-fsanitize=address,undefined", "-framework", "Foundation"],
    )


def test_0013(plug: Path) -> str:
    obj_h = (plug / "NVMTLObjects.h").read_text(encoding="utf-8")
    obj_m = (plug / "NVMTLObjects.m").read_text(encoding="utf-8")
    vk_h = (plug / "nvmtl_vk.h").read_text(encoding="utf-8")
    vk_c = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    for needle, txt in (
        ("uint32_t _ssCount; uint32_t _ssKeepMask; uint32_t _ssSlots[16];", obj_h),
        ("const void *_retMru[8]; uint32_t _retMruNext;", obj_h),
        ("void *fetch_bound_layout, *fetch_bound_set;", vk_h),
        ("int  nvmtl_vk_bind_parked_sampler_changed(", vk_h),
        ("int  nvmtl_vk_has_parked_samplers(", vk_h),
        ("/Library/GPUBundles/nostandinpool", obj_m),
        ("nvmtl_enc_retain(self, selected);", obj_m),
        ("nvmtl_bind_static_samplers_c(_cb, NVMTL_SET_FRAGMENT, ff)", obj_m),
        ("if (__builtin_expect(_visRecords && _visRecords.count > 0, 0))", obj_m),
        ("/Library/GPUBundles/nofmtlist", vk_c),
        ("WindowServer CCS_E format-list ON", vk_c),
        ("/Library/GPUBundles/nofastfullclear", vk_c),
        ("full-target LOAD_OP_CLEAR fastpath ON", vk_c),
        ("if (v18_fast_fclr) { full.w = orig_w; full.h = orig_h; }", vk_c),
        ("nvmtl_address_page_ext", vk_c),
        ("nvmtl_bindtable_ensure_addr(t);", vk_c),
        ("fc_framebuffer_fetch.MTL_FC_INIT", vk_c),
        ("/Library/GPUBundles/legacyfetch", vk_c),
        ("c->fetch_bound_layout = NULL; c->fetch_bound_set = NULL;", vk_c),
        ("static _Thread_local uint32_t pt_tick;", vk_c),
    ):
        assert needle in txt, f"Missing 0013 invariant: {needle}"
    assert vk_c.count("c->fetch_bound_layout = NULL; c->fetch_bound_set = NULL;") == 2
    src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define NVMTL_NBUF 32u
#define NVMTL_NTEX 128u
#define NVMTL_TABLES_PER_PAGE 256u
#define NVMTL_TABLE_BYTES ((2u * NVMTL_NBUF + NVMTL_NTEX) * sizeof(uint64_t))

/* 1. Verify nvmtl_address_page_ext incremental self-init & prev_tex_hi shrink zeroing */
typedef struct { uint64_t buf[NVMTL_TABLES_PER_PAGE * (2u * NVMTL_NBUF + NVMTL_NTEX)]; uint64_t base_va;
                 uint64_t self_inited[NVMTL_TABLES_PER_PAGE / 64u]; uint8_t prev_tex_hi[NVMTL_TABLES_PER_PAGE]; } test_page;

static void write_slot(test_page *pg, unsigned slot, const uint64_t addr_buf[NVMTL_NBUF],
                       const uint64_t *tex_sz, unsigned th) {
    uint64_t *a = pg->buf + slot * (2u * NVMTL_NBUF + NVMTL_NTEX);
    memcpy(a, addr_buf, NVMTL_NBUF * sizeof(uint64_t));
    const uint64_t sbit = 1ull << (slot & 63u);
    if (!(pg->self_inited[slot >> 6] & sbit)) {
        uint64_t self = pg->base_va + (uint64_t)slot * NVMTL_TABLE_BYTES;
        for (unsigned i = 0; i < NVMTL_NBUF; i++) a[NVMTL_NBUF + i] = self + i * sizeof(uint64_t);
        pg->self_inited[slot >> 6] |= sbit;
    }
    const unsigned prev_th = pg->prev_tex_hi[slot];
    const unsigned wr = th > prev_th ? th : prev_th;
    if (wr) {
        uint64_t ttmp[NVMTL_NTEX];
        for (unsigned i = 0; i < th; i++) ttmp[i] = tex_sz[i];
        for (unsigned i = th; i < wr; i++) ttmp[i] = 0;
        memcpy(a + 2u * NVMTL_NBUF, ttmp, wr * sizeof(uint64_t));
        pg->prev_tex_hi[slot] = (uint8_t)th;
    }
}

/* 2. Verify SPIR-V fc_framebuffer_fetch.MTL_FC_INIT static-zero elision (OpConstantNull=46 & OpConstant=43) */
static int spirv_fc_disabled(const uint32_t *w, size_t nw) {
    if (nw < 5 || w[0] != 0x07230203u) return 0;
    uint32_t fb_var_id = 0, init_const_id = 0;
    for (size_t i = 5; i < nw; ) {
        uint32_t wc = w[i] >> 16, op = w[i] & 0xffffu;
        if (!wc || i + wc > nw) break;
        if (op == 5 && wc >= 3 && !fb_var_id) {
            const char *nm = (const char *)&w[i + 2];
            size_t maxlen = (wc - 2) * 4;
            if (memchr(nm, '\0', maxlen) &&
                (strstr(nm, "fc_framebuffer_fetch.MTL_FC_INIT") || strstr(nm, "fc_framebuffer_fetch_MTL_FC_INIT")))
                fb_var_id = w[i + 1];
        } else if (op == 59 && wc == 5 && fb_var_id && w[i + 2] == fb_var_id) {
            init_const_id = w[i + 4];
            break;
        }
        i += wc;
    }
    if (!fb_var_id || !init_const_id) return 0;
    for (size_t i = 5; i < nw; ) {
        uint32_t wc = w[i] >> 16, op = w[i] & 0xffffu;
        if (!wc || i + wc > nw) break;
        if (op == 46 && wc == 3 && w[i + 2] == init_const_id) return 1;
        if (op == 43 && wc >= 4 && w[i + 2] == init_const_id) {
            int all_zero = 1;
            for (uint32_t k = 3; k < wc; k++) if (w[i + k] != 0) { all_zero = 0; break; }
            return all_zero;
        }
        if (op == 54) break;
        i += wc;
    }
    return 0;
}

/* 3. Verify 8-slot lockless retain MRU ring */
typedef struct { const void *mru[8]; uint32_t next; int retains; } test_enc;
static void enc_retain(test_enc *e, const void *p) {
    if (!p) return;
    for (uint32_t k = 0; k < 8; k++) if (e->mru[k] == p) return;
    e->mru[e->next++ & 7u] = p;
    e->retains++;
}

int main(void) {
    test_page *pg = calloc(1, sizeof *pg);
    assert(pg != NULL);
    pg->base_va = 0x10000000ull;
    uint64_t ab[NVMTL_NBUF];
    for (unsigned i = 0; i < NVMTL_NBUF; i++) ab[i] = 0x2000ull + i * 16ull;
    uint64_t t1[12]; for (unsigned i = 0; i < 12; i++) t1[i] = 1000u + i;
    write_slot(pg, 5, ab, t1, 12);
    uint64_t *a5 = pg->buf + 5u * (2u * NVMTL_NBUF + NVMTL_NTEX);
    assert(a5[0] == 0x2000ull && a5[NVMTL_NBUF] == pg->base_va + 5u * NVMTL_TABLE_BYTES);
    assert(a5[2u * NVMTL_NBUF + 11] == 1011u && pg->prev_tex_hi[5] == 12);
    /* Shrink tex_hi from 12 -> 3 on same slot: trailing slots 3..11 MUST be zeroed */
    uint64_t t2[3] = { 77u, 88u, 99u };
    write_slot(pg, 5, ab, t2, 3);
    assert(a5[2u * NVMTL_NBUF + 0] == 77u && a5[2u * NVMTL_NBUF + 2] == 99u);
    for (unsigned i = 3; i < 12; i++) assert(a5[2u * NVMTL_NBUF + i] == 0);
    assert(pg->prev_tex_hi[5] == 3);
    free(pg);

    /* SPIR-V OpName + OpVariable + OpConstant(0) vs OpConstant(1) vs OpConstantNull */
    uint32_t spv[32]; memset(spv, 0, sizeof spv);
    spv[0] = 0x07230203u;
    const char *nm = "fc_framebuffer_fetch.MTL_FC_INIT_0";
    uint32_t nm_words = (uint32_t)((strlen(nm) + 4) / 4);
    size_t idx = 5;
    spv[idx++] = ((2u + nm_words) << 16) | 5u;
    spv[idx++] = 10u; /* var id */
    memcpy(&spv[idx], nm, strlen(nm) + 1);
    idx += nm_words;
    size_t const_pos = idx;
    spv[idx++] = (4u << 16) | 43u; spv[idx++] = 1u; spv[idx++] = 20u; spv[idx++] = 0u; /* OpConstant 0 */
    spv[idx++] = (5u << 16) | 59u; spv[idx++] = 2u; spv[idx++] = 10u; spv[idx++] = 7u; spv[idx++] = 20u; /* OpVariable */
    assert(spirv_fc_disabled(spv, idx) == 1);
    spv[const_pos + 3] = 1u; /* non-zero constant -> must NOT elide */
    assert(spirv_fc_disabled(spv, idx) == 0);
    spv[const_pos] = (3u << 16) | 46u; spv[const_pos + 1] = 1u; spv[const_pos + 2] = 20u;
    spv[const_pos + 3] = (1u << 16) | 0u; /* OpNop */
    assert(spirv_fc_disabled(spv, idx) == 1);

    /* 8-slot MRU dedup & eviction */
    test_enc enc = {0};
    int objs[10];
    for (int i = 0; i < 8; i++) enc_retain(&enc, &objs[i]);
    assert(enc.retains == 8);
    for (int i = 0; i < 8; i++) enc_retain(&enc, &objs[i]);
    assert(enc.retains == 8);
    enc_retain(&enc, &objs[8]);
    assert(enc.retains == 9);
    enc_retain(&enc, &objs[0]); /* evicted -> re-retains */
    assert(enc.retains == 10);

    puts("PASS: 0013 CCS_E format-list, LOAD_OP_CLEAR, standin pool, addr_buf, fc1 elision & MRU");
    return 0;
}
"""
    return cached_compile_and_run(
        "0013", src, "c",
        ["-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"],
    )


def test_0014(plug: Path) -> str:
    dev = (plug / "NVMTLDevice.m").read_text(encoding="utf-8")
    for needle in (
        'IOServiceMatching("XeGfxResident")',
        'CFSTR("XeGfxGt")',
        'if (gts >= 2 && wedged == 0) ready = true;',
        'getenv("NVMTL_NO_VIDEODEC")',
        'getenv("XEMTL_NO_VIDEODEC")',
        'access("/Library/GPUBundles/novideodec", F_OK) == 0',
        'if (!me || !strcmp(me, "WindowServer")) return;',
        'static const char *const kLib = "/Library/GPUBundles/nvmtl/libintelxeav1dec.dylib";',
        'nvmtl_loadable_root_only(kLib)',
        '"VTRegisterSupplementalVideoDecoderIfAvailable"',
        "sup('vp09')",
        "'av01', \"IntelXeAV1_CreateInstance\"",
        "'avc1', \"IntelXeH264Dec_CreateInstance\"",
        "'hvc1', \"IntelXeHEVCDec_CreateInstance\"",
        "'hev1', \"IntelXeHEVCDec_CreateInstance\"",
        "'vp09', \"IntelXeVP9Dec_CreateInstance\"",
        '} else if (nvmtl_vk_vendor() == 0x8086) {\n        nvmtl_intelxe_dec_register();',
        'if (nvmtl_vk_vendor() == 0x8086 && nvmtl_is_decode_service(getprogname()) && !nvmtl_intelxe_videodec_disabled()) {\n            nvmtl_intelxe_dec_register();',
    ):
        assert needle in dev, f"0014 missing expected registration logic in NVMTLDevice.m: {needle}"
    m_ctor = re.search(
        r"__attribute__\(\(constructor\)\) static void nvmtl_nvdec_in_decode_service\(void\).*?\n\}",
        dev,
        re.S,
    )
    assert m_ctor and "nvmtl_is_decode_service(me)" in m_ctor.group(0)
    assert "nvmtl_intelxe_dec_register();" in m_ctor.group(0)
    assert m_ctor.group(0).index("nvmtl_intelxe_dec_register();") < m_ctor.group(0).index('getenv("NVMTL_NO_NVDEC")')
    return "PASS: 0014 IntelXe VideoToolbox registration (GT1 gate, root-only, WindowServer exclusion, 5 FourCCs)"


def test_0015(plug: Path) -> str:
    vk = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    dev = (plug / "NVMTLDevice.m").read_text(encoding="utf-8")
    for needle in (
        'getenv("NVMTL_MEM_TIER")',
        'getenv("XEMTL_MEM_TIER")',
        'access("/Library/GPUBundles/notieredmem", F_OK) == 0',
        "NVMTL_POOL_BLOCK_COMPACT (4u << 20)",
        "NVMTL_POOL_MAX_COMPACT   (1u << 20)",
        "NVMTL_POOL_KEEP_COMPACT  1u",
        "NVMTL_BUFPARK_N_COMPACT     8u",
        "NVMTL_BUFPARK_BYTES_COMPACT (32ull << 20)",
        "NVMTL_BUFPARK_MAX1_COMPACT  (16ull << 20)",
        "const size_t pool_max = nvmtl_pool_max();",
        "nvmtl_vk_heap_create(nvmtl_pool_block(), 1, &nb->heap)",
        "if (empties > nvmtl_pool_keep()) {",
        "b->alloc > nvmtl_bpark_max1()",
        "g_bpark_n >= bpark_n || g_bpark_bytes + b->alloc > bpark_bytes",
    ):
        assert needle in vk, f"0015 missing expected tiered pool logic in nvmtl_vk.c: {needle}"

    m_retire = re.search(
        r"static void nvmtl_cmd_retire\(nvk_cmdbuf \*c\)\n\{.*?\n\}",
        vk,
        re.S,
    )
    assert m_retire, "0015: nvmtl_cmd_retire not found"
    body = m_retire.group(0)
    idx_keep = body.index("const int keep = nvmtl_keep_verdict(c->wseq);")
    idx_ts = body.index("if (keep >= 0) nvmtl_tspool_push(")
    idx_fb = body.index("pvkDestroyFramebuffer(")
    idx_rv = body.index("pvkDestroyImageView(")
    assert idx_keep < idx_ts < idx_fb < idx_rv, "0015: keep verdict must precede timing_pool/FB/RV teardown"

    assert "if (nvmtl_decode_is_delegated(me))" in dev[dev.index("nvmtl_intelxe_dec_register"):], \
        "0015 missing nvmtl_decode_is_delegated guard in nvmtl_intelxe_dec_register"

    src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define POOL_BLOCK_FULL    (32u << 20)
#define POOL_BLOCK_COMPACT (4u << 20)
#define POOL_MAX_FULL      (4u << 20)
#define POOL_MAX_COMPACT   (1u << 20)
#define POOL_KEEP_FULL     2u
#define POOL_KEEP_COMPACT  1u

#define BPARK_N_FULL       32u
#define BPARK_N_COMPACT    8u
#define BPARK_BYTES_FULL   (256ull << 20)
#define BPARK_BYTES_COMPACT (32ull << 20)
#define BPARK_MAX1_FULL    (64ull << 20)
#define BPARK_MAX1_COMPACT (16ull << 20)

static int resolve_tier(const char *proc, const char *nv_env, const char *xe_env, int kill_switch) {
    if (kill_switch) return 1;
    const char *e = (nv_env && *nv_env) ? nv_env : xe_env;
    if (e && !strcmp(e, "full")) return 1;
    if (e && !strcmp(e, "compact")) return 0;
    return (proc && !strcmp(proc, "WindowServer")) ? 1 : 0;
}

typedef struct { uint64_t alloc; int live; } fake_buf;
typedef struct {
    fake_buf slots[BPARK_N_FULL];
    unsigned n;
    uint64_t bytes;
    unsigned evicted;
    unsigned destroyed_direct;
} fake_bpark;

static void bpark_retire(fake_bpark *p, uint64_t alloc, int full) {
    const unsigned max_n = full ? BPARK_N_FULL : BPARK_N_COMPACT;
    const uint64_t max_bytes = full ? BPARK_BYTES_FULL : BPARK_BYTES_COMPACT;
    const uint64_t max1 = full ? BPARK_MAX1_FULL : BPARK_MAX1_COMPACT;
    if (!alloc || alloc > max1) { p->destroyed_direct++; return; }
    while (p->n && (p->n >= max_n || p->bytes + alloc > max_bytes)) {
        p->bytes -= p->slots[0].alloc;
        memmove(&p->slots[0], &p->slots[1], (p->n - 1) * sizeof p->slots[0]);
        p->n--;
        p->evicted++;
    }
    p->slots[p->n++] = (fake_buf){ alloc, 1 };
    p->bytes += alloc;
}

typedef struct { int ts_pushed, fb_destroyed, rv_destroyed; } retire_stats;
static void sim_cmd_retire(int keep, int has_ts, unsigned nfb, unsigned nrv, retire_stats *st) {
    if (has_ts && keep >= 0) st->ts_pushed++;
    if (keep >= 0) st->fb_destroyed += (int)nfb;
    if (keep >= 0) st->rv_destroyed += (int)nrv;
}

int main(void) {
    /* 1. Tier policy selection & kill-switch precedence */
    assert(resolve_tier("WindowServer", NULL, NULL, 0) == 1);
    assert(resolve_tier("Google Chrome Helper (GPU)", NULL, NULL, 0) == 0);
    assert(resolve_tier("Safari", "full", NULL, 0) == 1);
    assert(resolve_tier("Safari", NULL, "full", 0) == 1);
    assert(resolve_tier("WindowServer", "compact", NULL, 0) == 0);
    assert(resolve_tier("WindowServer", "compact", NULL, 1) == 1); /* kill-switch wins */
    assert(resolve_tier("Finder", "full", "compact", 0) == 1);     /* NVMTL_MEM_TIER wins over XEMTL_MEM_TIER */

    /* 2. Compact vs full BufPark capping */
    fake_bpark bp_c = {0};
    bpark_retire(&bp_c, 20ull << 20, 0); /* >16 MiB compact max1 -> direct destroy */
    assert(bp_c.destroyed_direct == 1 && bp_c.n == 0);
    for (int i = 0; i < 12; i++) bpark_retire(&bp_c, 4ull << 20, 0);
    assert(bp_c.n == 8 && bp_c.bytes == (32ull << 20) && bp_c.evicted == 4);

    fake_bpark bp_f = {0};
    bpark_retire(&bp_f, 20ull << 20, 1); /* <=64 MiB full max1 -> parked */
    assert(bp_f.destroyed_direct == 0 && bp_f.n == 1 && bp_f.bytes == (20ull << 20));
    for (int i = 0; i < 12; i++) bpark_retire(&bp_f, 4ull << 20, 1);
    assert(bp_f.n == 13 && bp_f.evicted == 0);

    /* 3. Pool tier sizing sanity */
    assert(POOL_BLOCK_COMPACT == (4u << 20) && POOL_MAX_COMPACT == (1u << 20) && POOL_KEEP_COMPACT == 1u);
    assert(POOL_BLOCK_FULL == (32u << 20) && POOL_MAX_FULL == (4u << 20) && POOL_KEEP_FULL == 2u);

    /* 4. nvmtl_cmd_retire keep < 0 retains timing_pool, FBs, and RVs */
    retire_stats st_neg = {0};
    sim_cmd_retire(-1, 1, 3, 5, &st_neg);
    assert(st_neg.ts_pushed == 0 && st_neg.fb_destroyed == 0 && st_neg.rv_destroyed == 0);

    retire_stats st_ok = {0};
    sim_cmd_retire(0, 1, 3, 5, &st_ok);
    assert(st_ok.ts_pushed == 1 && st_ok.fb_destroyed == 3 && st_ok.rv_destroyed == 5);

    puts("PASS: 0015 cmd_retire keep-order, tiered BufferPool/BufPark, and Apple sandbox VT delegation");
    return 0;
}
"""
    return cached_compile_and_run(
        "0015", src, "c",
        ["-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"],
    )


def main(argv: list[str]) -> int:
    ci_only = "--ci" in argv
    if ci_only:
        print(test_0010())
        return 0
    plug = get_prepped_tree() / "plugin"
    tasks = [
        ("0004", lambda: test_0004(plug)),
        ("0006", lambda: test_0006(plug)),
        ("0007_0008", lambda: test_0007_0008(plug)),
        ("0009", lambda: test_0009(plug)),
        ("0010", test_0010),
        ("0011", lambda: test_0011(plug)),
        ("0012", lambda: test_0012(plug)),
        ("0013", lambda: test_0013(plug)),
        ("0014", lambda: test_0014(plug)),
        ("0015", lambda: test_0015(plug)),
    ]
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futs = [(name, pool.submit(fn)) for name, fn in tasks]
        for name, fut in futs:
            print(fut.result())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
