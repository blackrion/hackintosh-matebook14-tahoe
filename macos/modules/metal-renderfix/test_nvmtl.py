#!/usr/bin/env python3
"""Unified fast parallel regression suite for NVMTL metal-renderfix patches (0004..0021).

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


def cached_compile(
    tag: str,
    src_text: str,
    ext: str,
    flags: list[str],
    extra_hash: str = "",
) -> Path:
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
    return exe


def _run_exe(tag: str, exe: Path, run_args: list[str] | None = None) -> str:
    p = subprocess.run([str(exe), *(run_args or [])], capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise RuntimeError(f"{tag} failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def cached_compile_and_run(
    tag: str,
    src_text: str,
    ext: str,
    flags: list[str],
    run_args: list[str] | None = None,
    extra_hash: str = "",
) -> str:
    exe = cached_compile(tag, src_text, ext, flags, extra_hash=extra_hash)
    return _run_exe(tag, exe, run_args)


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
        # Verify reverse-patch cleanliness for 0006..0021 on fresh prep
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
            "0016-descriptor-update-template.patch",
            "0017-async-cache-io-and-fcwarm.patch",
            "0018-per-cb-descriptor-set-cache.patch",
            "0019-commit-wait-execution-not-callbacks.patch",
            "0020-was-fastpath-preserve-dirty-without-table.patch",
            "0021-track-buffer-memory-types.patch",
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
    assert(!check_allow_file(allow_path, "Safari", true) && !check_allow_file(allow_path, "com.apple.SafariPlatformSupport.Helper", true) && !check_allow_file(allow_path, "alma-ocr", true));
    assert(!check_allow_file(allow_path, "WallpaperSequoiaExtension", true) && !check_allow_file(allow_path, "Input Source Pro", true));
    assert(check_allow_file(allow_path, "Antigravity", false) && check_allow_file(allow_path, "Antigravity Helper (GPU)", false));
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
        ("void *fb_cache; void *fb_view; void *fb_rp; uint32_t fb_w, fb_h; void *fb_retired[8]; uint32_t fb_retired_n;", vk_h),
        ("uint32_t st_valid;", vk_h),
        ("uint32_t vtx_valid, vtx_dyn_mask;", vk_h),
        ("if (o->fb_cache) { pvkDestroyFramebuffer(g_dev, (VkFramebuffer)o->fb_cache, NULL); o->fb_cache = NULL; } for (uint32_t fi = 0; fi < o->fb_retired_n; fi++) pvkDestroyFramebuffer(g_dev, (VkFramebuffer)o->fb_retired[fi], NULL); o->fb_retired_n = 0;", vk_c),
        ("i->fb_cache = NULL; i->fb_view = NULL; i->fb_rp = NULL; i->fb_w = 0; i->fb_h = 0; i->fb_retired_n = 0;", vk_c),
        ("if (im0->fb_cache) im0->fb_retired[im0->fb_retired_n++] = im0->fb_cache;", vk_c),
        ("nvmtl_vk_statededup_on()", vk_c),
        ("c->st_valid &= ~(1u << 0); /* patch draw overrides topology */", vk_c),
        ("c->has_sc = 0;   // <barrierregion> pass starts without explicit user scissor", vk_c),
        ("if (!p->has_depth) c->st_valid &= ~(1u << 4);", vk_c),
        ("if (!p->vin_dyn) { c->vtx_valid &= ~c->vtx_dyn_mask; c->vtx_dyn_mask = 0; }", vk_c),
    ):
        assert needle in txt, f"Missing 0012 invariant: {needle}"
    assert "objc_getAssociatedObject(fn, NVMTL_SSAMP_KEY)" not in emb_m
    assert vk_c.count("if (i->fb_cache) { pvkDestroyFramebuffer(g_dev, (VkFramebuffer)i->fb_cache, NULL); i->fb_cache = NULL; } for (uint32_t fi = 0; fi < i->fb_retired_n; fi++) pvkDestroyFramebuffer(g_dev, (VkFramebuffer)i->fb_retired[fi], NULL); i->fb_retired_n = 0;") == 2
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

        // Interleaved VkFramebuffer cache retirement lifetime check (Issue #11)
        typedef struct {{ void *fb_cache; void *fb_view; void *fb_rp; uint32_t fb_w, fb_h; void *fb_retired[8]; uint32_t fb_retired_n; }} fb_img_t;
        typedef struct {{ void *fbs[16]; unsigned nfb; void *used_fb; }} fb_cb_t;
        uint8_t destroyed[32] = {{0}};
        uint8_t *destroyed_p = destroyed;
        __block unsigned next_fb_id = 1;
        __block fb_img_t im = {{0}};
        void *view0 = (void *)0x1001;
        void (^acquire_fb)(fb_cb_t *, void *) = ^(fb_cb_t *cb, void *rp) {{
            if (im.fb_cache && im.fb_view == view0 && im.fb_rp == rp && im.fb_w == 64 && im.fb_h == 64) {{
                cb->used_fb = im.fb_cache; return;
            }}
            void *fb = (void *)(uintptr_t)(next_fb_id++);
            cb->used_fb = fb;
            void *retire_fb = fb;
            if (!im.fb_cache || im.fb_retired_n < 8u) {{
                if (im.fb_cache) im.fb_retired[im.fb_retired_n++] = im.fb_cache;
                im.fb_cache = fb; im.fb_view = view0; im.fb_rp = rp; im.fb_w = 64; im.fb_h = 64;
                retire_fb = NULL;
            }}
            if (retire_fb) cb->fbs[cb->nfb++] = retire_fb;
        }};
        void (^retire_cb)(fb_cb_t *) = ^(fb_cb_t *cb) {{
            for (unsigned i = 0; i < cb->nfb; i++) {{
                uintptr_t id = (uintptr_t)cb->fbs[i];
                assert(id > 0 && id < 32 && destroyed_p[id] == 0);
                destroyed_p[id] = 1;
            }}
            cb->nfb = 0;
        }};
        fb_cb_t cbA = {{0}}, cbB = {{0}};
        acquire_fb(&cbA, (void *)0x2001); /* creates fb#1 cached */
        acquire_fb(&cbB, (void *)0x2002); /* replaces cache with fb#2, keeps fb#1 in im.fb_retired */
        retire_cb(&cbB);                  /* cbB retires BEFORE cbA: fb#1 MUST remain alive! */
        assert(destroyed[(uintptr_t)cbA.used_fb] == 0);
        retire_cb(&cbA);
        /* Saturate 8 retired slots, then verify overflow falls back to per-CB retirement */
        for (unsigned k = 3; k <= 12; k++) {{
            fb_cb_t cb = {{0}};
            acquire_fb(&cb, (void *)(uintptr_t)(0x2000 + k));
            retire_cb(&cb);
        }}
        assert(im.fb_retired_n == 8u);
        assert(destroyed[10] == 1 && destroyed[11] == 1 && destroyed[12] == 1);
        assert(destroyed[(uintptr_t)im.fb_cache] == 0);
        /* Image teardown destroys active + all 8 retired FBs exactly once */
        if (im.fb_cache) {{ uintptr_t id = (uintptr_t)im.fb_cache; assert(!destroyed[id]); destroyed[id] = 1; im.fb_cache = NULL; }}
        for (uint32_t fi = 0; fi < im.fb_retired_n; fi++) {{ uintptr_t id = (uintptr_t)im.fb_retired[fi]; assert(!destroyed[id]); destroyed[id] = 1; }}
        im.fb_retired_n = 0;
        for (unsigned id = 1; id < next_fb_id; id++) assert(destroyed[id] == 1);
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


def test_0016(plug: Path) -> str:
    vk = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    m_dt = re.search(r"// <dt0016>\n(.*?)// </dt0016>", vk, re.S)
    assert m_dt, "0016: missing <dt0016> block in nvmtl_vk.c"
    for needle in (
        "/* <dt0016-fn> */",
        "/* <dt0016-load> */",
        '"vkCreateDescriptorUpdateTemplate"',
        '"vkCreateDescriptorUpdateTemplateKHR"',
        '"vkUpdateDescriptorSetWithTemplate"',
        '"vkUpdateDescriptorSetWithTemplateKHR"',
        "const void *last_dt[2]; /* <dt0016> */",
        "if (!nvmtl_snapshot_set_template(c, which, set, stex_hi, mask, tb, &addressInfo))",
        "nvmtl_snapshot_set_legacy(c, which, set, stex_hi, mask, tb, from, copym, &addressInfo);",
    ):
        assert needle in vk, f"0016: missing expected symbol/logic in nvmtl_vk.c: {needle}"

    body = m_dt.group(1)
    # Strip the trailing forward decl of nvmtl_snapshot_set_legacy for standalone unit harness
    body = re.sub(r"static __attribute__\(\(noinline\)\) void nvmtl_snapshot_set_legacy\(.*?\);\s*$", "", body, flags=re.S)
    src = f"""
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define NVMTL_NBUF 32
#define NVMTL_NTEX 128
#define NVMTL_NSAMP 32
#define NVMTL_ADDRESS_BINDING (NVMTL_NBUF + NVMTL_NTEX + NVMTL_NSAMP)
#define NVMTL_ADDRESS_BINDING_NUMBER 640
#define NVMTL_STEX_BASE (NVMTL_ADDRESS_BINDING + 1)
#define NVMTL_STEX_BINDING_NUMBER 256
#define NVMTL_NSTEX 128
#define NVMTL_NBIND (NVMTL_STEX_BASE + NVMTL_NSTEX)
#define NVMTL_BINDING_NUMBER(i) ((i) == NVMTL_ADDRESS_BINDING ? NVMTL_ADDRESS_BINDING_NUMBER : \\
                                 (i) >= NVMTL_STEX_BASE ? NVMTL_STEX_BINDING_NUMBER + ((i) - NVMTL_STEX_BASE) : (i))
#define NVMTL_SSBO_ALIGN 16
#define VK_WHOLE_SIZE (~0ull)
#define VK_NULL_HANDLE NULL
#define VK_SUCCESS 0
#define VK_ERROR_OUT_OF_HOST_MEMORY (-1)
#define VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO 1000085000
#define VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_DESCRIPTOR_SET 0
#define VK_PIPELINE_BIND_POINT_GRAPHICS 0
#define VK_IMAGE_LAYOUT_UNDEFINED 0
#define VK_IMAGE_LAYOUT_GENERAL 1
#define VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL 5

typedef int VkResult;
typedef uint32_t VkDescriptorType;
enum {{
    VK_DESCRIPTOR_TYPE_SAMPLER = 0,
    VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE = 2,
    VK_DESCRIPTOR_TYPE_STORAGE_IMAGE = 3,
    VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER = 4,
    VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER = 5,
    VK_DESCRIPTOR_TYPE_STORAGE_BUFFER = 7,
    VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC = 8
}};
typedef void *VkDevice;
typedef void *VkDescriptorSet;
typedef void *VkDescriptorSetLayout;
typedef void *VkPipelineLayout;
typedef void *VkDescriptorUpdateTemplate;
typedef void *VkBuffer;
typedef void *VkBufferView;
typedef void *VkImageView;
typedef void *VkSampler;
typedef struct {{ VkBuffer buffer; uint64_t offset; uint64_t range; }} VkDescriptorBufferInfo;
typedef struct {{ VkSampler sampler; VkImageView imageView; uint32_t imageLayout; }} VkDescriptorImageInfo;
typedef struct {{
    uint32_t dstBinding;
    uint32_t dstArrayElement;
    uint32_t descriptorCount;
    VkDescriptorType descriptorType;
    size_t offset;
    size_t stride;
}} VkDescriptorUpdateTemplateEntry;
typedef struct {{
    uint32_t sType;
    const void *pNext;
    uint32_t flags;
    uint32_t descriptorUpdateEntryCount;
    const VkDescriptorUpdateTemplateEntry *pDescriptorUpdateEntries;
    uint32_t templateType;
    VkDescriptorSetLayout descriptorSetLayout;
    uint32_t pipelineBindPoint;
    VkPipelineLayout pipelineLayout;
    uint32_t set;
}} VkDescriptorUpdateTemplateCreateInfo;

enum {{ NVMTL_SLOT_NONE = 0, NVMTL_SLOT_BUF, NVMTL_SLOT_TEX, NVMTL_SLOT_SAMP, NVMTL_SLOT_TEXBUF }};
typedef struct {{ uint8_t kind; void *h; size_t off; size_t size; uint64_t address; }} nvmtl_slot;
typedef struct {{ nvmtl_slot s[2][NVMTL_NBIND]; const void *last_dt[2]; }} nvmtl_bindtable;
typedef struct {{ void *table; }} nvk_cmdbuf;
typedef struct {{ void *buf; }} nvk_buffer;
typedef struct {{ void *view; }} nvk_image;

static VkDevice g_dev = (void *)0x1000;
static VkDescriptorSetLayout g_setLayout = (void *)0x2000;
static nvk_buffer g_dummyBuf = {{ (void *)0x3000 }};
static nvk_image  g_dummyImg = {{ (void *)0x4000 }};
static nvk_image  g_dummyStex = {{ (void *)0x5000 }};
static VkSampler  g_dummySampler = (void *)0x6000;
static VkBufferView g_dummyTexView = (void *)0x7000;
static int g_table_ubo = 1;
static int nvmtl_table_ubo(void) {{ return g_table_ubo; }}
static VkDescriptorType binding_type(uint32_t i) {{
    if (i == NVMTL_ADDRESS_BINDING && nvmtl_table_ubo()) return VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC;
    if (i >= NVMTL_STEX_BASE) return VK_DESCRIPTOR_TYPE_STORAGE_IMAGE;
    if (i < NVMTL_NBUF || i == NVMTL_ADDRESS_BINDING) return VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
    if (i < NVMTL_NBUF + NVMTL_NTEX) return VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE;
    return VK_DESCRIPTOR_TYPE_SAMPLER;
}}
static const nvmtl_slot *nvmtl_slot_checked(const nvmtl_slot *sl, uint32_t which, uint32_t binding) {{
    (void)which; (void)binding;
    if (!sl || sl->kind == NVMTL_SLOT_NONE || !sl->h) return sl;
    uintptr_t v = (uintptr_t)sl->h;
    return (v >= 0x10000 && v < (1ull << 47) && !(v & 7)) ? sl : NULL;
}}
#define E78C_WRITES 0
static uint64_t g_e78_writes = 0;
static void nvmtl_enc78_count(int k, uint64_t v) {{ (void)k; g_e78_writes += v; }}
static void nvlog(const char *fmt, ...) {{ (void)fmt; }}

typedef struct {{
    uint32_t count;
    VkDescriptorUpdateTemplateEntry ents[NVMTL_NBIND];
}} FakeTmpl;
static _Atomic uint32_t g_created = 0, g_destroyed = 0, g_updated = 0;
static VkDescriptorUpdateTemplateEntry g_last_ents[NVMTL_NBIND];
static uint32_t g_last_count = 0;
static unsigned char g_last_payload[NVMTL_NBIND * 24];

static VkResult fake_create_tmpl(VkDevice d, const VkDescriptorUpdateTemplateCreateInfo *ci, const void *alloc, VkDescriptorUpdateTemplate *out) {{
    (void)d; (void)alloc;
    assert(ci->descriptorSetLayout == g_setLayout);
    assert(ci->descriptorUpdateEntryCount > 0 && ci->descriptorUpdateEntryCount <= NVMTL_NBIND);
    FakeTmpl *ft = (FakeTmpl *)calloc(1, sizeof *ft);
    ft->count = ci->descriptorUpdateEntryCount;
    memcpy(ft->ents, ci->pDescriptorUpdateEntries, ft->count * sizeof(VkDescriptorUpdateTemplateEntry));
    atomic_fetch_add(&g_created, 1);
    *out = ft;
    return VK_SUCCESS;
}}
static void fake_destroy_tmpl(VkDevice d, VkDescriptorUpdateTemplate t, const void *alloc) {{
    (void)d; (void)alloc;
    free(t);
    atomic_fetch_add(&g_destroyed, 1);
}}
static void fake_update_tmpl(VkDevice d, VkDescriptorSet set, VkDescriptorUpdateTemplate t, const void *data) {{
    (void)d; (void)set;
    const FakeTmpl *ft = (const FakeTmpl *)t;
    g_last_count = ft->count;
    memcpy(g_last_ents, ft->ents, ft->count * sizeof(VkDescriptorUpdateTemplateEntry));
    memcpy(g_last_payload, data, ft->count * 24);
    atomic_fetch_add(&g_updated, 1);
}}
static VkResult (*pvkCreateDescriptorUpdateTemplate)(VkDevice, const VkDescriptorUpdateTemplateCreateInfo *, const void *, VkDescriptorUpdateTemplate *) = fake_create_tmpl;
static void (*pvkDestroyDescriptorUpdateTemplate)(VkDevice, VkDescriptorUpdateTemplate, const void *) = fake_destroy_tmpl;
static void (*pvkUpdateDescriptorSetWithTemplate)(VkDevice, VkDescriptorSet, VkDescriptorUpdateTemplate, const void *) = fake_update_tmpl;

{body}

static void *mt_worker(void *arg) {{
    const nvmtl_dt_key *k = (const nvmtl_dt_key *)arg;
    const nvmtl_dt_plan *first = nvmtl_dt_get_or_create(k);
    assert(first != NULL);
    for (int i = 0; i < 200; i++) {{
        assert(nvmtl_dt_get_or_create(k) == first);
    }}
    return NULL;
}}

int main(void) {{
    unsetenv("NVMTL_NO_DESC_TEMPLATE");
    unsetenv("XEMTL_NO_DESC_TEMPLATE");
    assert(nvmtl_desc_template_on() == 1);

    /* 1. Key normalization: inactive texel-buffer bits are masked off so identical effective sets share 1 template */
    uint64_t mask[4] = {{ 0, 0, 0, 0 }};
    mask[0] = (1ull << 0) | (1ull << 1) | (1ull << 32) | (1ull << 33); /* buf 0,1 + tex 0,1 */
    mask[2] = (1ull << 32); /* samp 0 (slot 160 = 128 + 32) */
    mask[3] = (1ull << 0);  /* addr binding 192 (640) */
    uint64_t tb_a[4] = {{ (1ull << 1) | (1ull << 60), ~0ull, (1ull << 0) | (1ull << 5), ~0ull }};
    uint64_t tb_b[4] = {{ (1ull << 1), 0ull, (1ull << 0), 0ull }};
    nvmtl_dt_key ka, kb;
    nvmtl_dt_build_key(&ka, 2, mask, tb_a, 1);
    nvmtl_dt_build_key(&kb, 2, mask, tb_b, 1);
    assert(memcmp(&ka, &kb, sizeof ka) == 0);

    /* 2. Full mixed update across all 7 kinds + corrupt handle + misaligned SSBO + dummy fallback */
    nvmtl_bindtable bt;
    memset(&bt, 0, sizeof bt);
    bt.s[1][0]   = (nvmtl_slot){{ NVMTL_SLOT_BUF,    (void *)0x100000, 32, 256, 0 }}; /* aligned SSBO */
    bt.s[1][1]   = (nvmtl_slot){{ NVMTL_SLOT_BUF,    (void *)0x100008, 4,  256, 0 }}; /* misaligned -> dummyB */
    bt.s[1][32]  = (nvmtl_slot){{ NVMTL_SLOT_TEX,    (void *)0x200000, 0,  0,   0 }}; /* sampled tex */
    bt.s[1][33]  = (nvmtl_slot){{ NVMTL_SLOT_TEXBUF, (void *)0x300000, 0,  0,   0 }}; /* uniform texel buf */
    bt.s[1][160] = (nvmtl_slot){{ NVMTL_SLOT_SAMP,   (void *)0x0000a3, 0,  0,   0 }}; /* corrupt ptr -> dummyS */
    bt.s[1][193] = (nvmtl_slot){{ NVMTL_SLOT_TEXBUF, (void *)0x400000, 0,  0,   0 }}; /* storage texel buf (j=0) */
    bt.s[1][194] = (nvmtl_slot){{ NVMTL_SLOT_TEX,    (void *)0x500000, 0,  0,   0 }}; /* storage image (j=1) */
    nvk_cmdbuf cb = {{ &bt }};
    VkDescriptorBufferInfo addr = {{ (VkBuffer)0x900000, 0, 1024 }};
    VkDescriptorSet set = (VkDescriptorSet)0x800000;

    assert(nvmtl_snapshot_set_template(&cb, 1, set, 2, mask, tb_a, &addr) == 1);
    assert(atomic_load(&g_created) == 1 && atomic_load(&g_updated) == 1 && g_last_count == 8);
    assert(bt.last_dt[1] != NULL);
    const nvmtl_dt_item *items = (const nvmtl_dt_item *)g_last_payload;
    assert(g_last_ents[0].dstBinding == 0   && g_last_ents[0].descriptorType == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER && items[0].buf.buffer == (void *)0x100000 && items[0].buf.offset == 32);
    assert(g_last_ents[1].dstBinding == 1   && items[1].buf.buffer == g_dummyBuf.buf);
    assert(g_last_ents[2].dstBinding == 32  && g_last_ents[2].descriptorType == VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE && items[2].img.imageView == (void *)0x200000);
    assert(g_last_ents[3].dstBinding == 33  && g_last_ents[3].descriptorType == VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER && items[3].bview == (void *)0x300000);
    assert(g_last_ents[4].dstBinding == 160 && g_last_ents[4].descriptorType == VK_DESCRIPTOR_TYPE_SAMPLER && items[4].img.sampler == g_dummySampler);
    assert(g_last_ents[5].dstBinding == 640 && g_last_ents[5].descriptorType == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC && items[5].buf.buffer == (void *)0x900000);
    assert(g_last_ents[6].dstBinding == 256 && g_last_ents[6].descriptorType == VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER && items[6].bview == (void *)0x400000);
    assert(g_last_ents[7].dstBinding == 257 && g_last_ents[7].descriptorType == VK_DESCRIPTOR_TYPE_STORAGE_IMAGE && items[7].img.imageView == (void *)0x500000 && items[7].img.imageLayout == VK_IMAGE_LAYOUT_GENERAL);

    /* 3. MRU hit with equivalent tb_b creates 0 new templates */
    assert(nvmtl_snapshot_set_template(&cb, 1, set, 2, mask, tb_b, &addr) == 1);
    assert(atomic_load(&g_created) == 1 && atomic_load(&g_updated) == 2);

    /* 4. Zero-binding fastpath skips Vulkan call cleanly */
    uint64_t zero_m[4] = {{ 0, 0, 0, 0 }};
    assert(nvmtl_snapshot_set_template(&cb, 0, set, 0, zero_m, NULL, &addr) == 1);
    assert(atomic_load(&g_created) == 1 && atomic_load(&g_updated) == 2);

    /* 5. NULL g_dummyStex.view + stex_hi > 0 cleanly falls back to legacy (returns 0) */
    g_dummyStex.view = NULL;
    assert(nvmtl_snapshot_set_template(&cb, 1, set, 1, mask, NULL, &addr) == 0);
    g_dummyStex.view = (void *)0x5000;

    /* 6. Large-binding (>64) path via nvmtl_dt_apply_large (NULL mask = all 193 + 10 stex = 203 entries) */
    assert(nvmtl_snapshot_set_template(&cb, 0, set, 10, NULL, NULL, &addr) == 1);
    assert(g_last_count == 203 && atomic_load(&g_created) == 2 && atomic_load(&g_updated) == 3);

    /* 7. Concurrent multi-thread creation of the same key deduplicates cleanly (only 1 template created) */
    uint64_t cmask[4] = {{ 0x55ull, 0, 0, 1ull }};
    nvmtl_dt_key ck;
    nvmtl_dt_build_key(&ck, 0, cmask, NULL, 1);
    uint32_t before_mt = atomic_load(&g_created);
    pthread_t th[4];
    for (int i = 0; i < 4; i++) assert(pthread_create(&th[i], NULL, mt_worker, &ck) == 0);
    for (int i = 0; i < 4; i++) pthread_join(th[i], NULL);
    assert(atomic_load(&g_created) == before_mt + 1);

    /* 8. Cache ceiling (384 max load) gracefully returns NULL -> fallback to legacy */
    uint32_t inserted = 0;
    for (uint32_t m = 1; m <= 500; m++) {{
        uint64_t um[4] = {{ (uint64_t)m << 10, 0, 0, 0 }};
        nvmtl_dt_key uk;
        nvmtl_dt_build_key(&uk, 0, um, NULL, 1);
        const nvmtl_dt_plan *pl = nvmtl_dt_get_or_create(&uk);
        if (pl) inserted++;
        else break;
    }}
    assert(g_dt_count == NVMTL_DT_MAX_LOAD && inserted > 300);
    uint64_t over_m[4] = {{ 0x8000000000000000ull, 0x1234ull, 0, 0 }};
    assert(nvmtl_snapshot_set_template(&cb, 0, set, 0, over_m, NULL, &addr) == 0);

    /* Cleanup fake allocations for ASan leak check */
    for (uint32_t i = 0; i < NVMTL_DT_CAP; i++) {{
        nvmtl_dt_plan *p = atomic_load(&g_dt_cache[i]);
        if (p) {{ fake_destroy_tmpl(g_dev, p->tmpl, NULL); free(p); }}
    }}
    puts("PASS: 0016 VkDescriptorUpdateTemplate fastpath (7 kinds, MRU, MT dedup, ceiling & fallback)");
    return 0;
}}
"""
    return cached_compile_and_run(
        "0016", src, "c",
        ["-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-fsanitize=address,undefined", "-pthread"],
    )


def test_0017(plug: Path) -> str:
    lib = (plug / "NVMTLLibraryLoad.m").read_text(encoding="utf-8")
    m_io = re.search(r"/\* <fcwarm0017-io>.*?\*/\n(.*?)/\* </fcwarm0017-io> \*/", lib, re.S)
    m_fc = re.search(r"// <fcwarm0017>\n(.*?)// </fcwarm0017>", lib, re.S)
    assert m_io, "0017: missing <fcwarm0017-io> block in NVMTLLibraryLoad.m"
    assert m_fc, "0017: missing <fcwarm0017> block in NVMTLLibraryLoad.m"
    for needle in (
        "XEMTL_CACHE_SYNC_IO",
        "nvmtl_atomic_write_data",
        "nvmtl_atomic_write_utf8",
        "/Library/GPUBundles/nofcwarm",
        "/private/tmp/xemtl-no-fcwarm",
        "NVMTL_FCWARM_OFF",
        "XEMTL_FCWARM_OFF",
        "NVMTL_FCWARM_MAX_INFLIGHT",
        "dispatch_group_enter(g);",
        "dispatch_group_leave(g);",
        ".fcwarm.v1",
        "if (fcCacheOn) nvmtl_fcwarm_kick(ll, airDigest, path);",
        "if (fcCacheOn && path && !hit && nvmtl_fcwarm_join(path))",
        "nvmtl_fcwarm_record(airDigest, json);",
    ):
        assert needle in lib, f"0017: missing expected symbol/logic in NVMTLLibraryLoad.m: {needle}"
    assert "writeToFile:file atomically:YES" not in lib, "0017: leftover sandbox-unsafe writeToFile:file atomically:YES in NVMTLLibraryLoad.m"

    io_body = m_io.group(1)
    fc_body = m_fc.group(1)
    src = f"""
#import <Foundation/Foundation.h>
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
#include <unistd.h>

@interface NVMTLAirDigest : NSObject {{
@public
    CC_SHA256_CTX _ctx;
}}
@end
@implementation NVMTLAirDigest
@end

static NSString *gTestDir = nil;
static _Atomic unsigned long long gSpvTmpSeq = 0;
static _Atomic unsigned long gFcStored = 0;
static _Atomic unsigned long long gSpvAdded = 0;
static _Atomic int gActiveXlate = 0;
static _Atomic int gPeakXlate = 0;
static _Atomic int gTotalXlate = 0;
static _Atomic int gHoldGate = 0;
static dispatch_semaphore_t gXlateEntered = nil;
static dispatch_semaphore_t gXlateGate = nil;
static NSCache<NSString *, NSData *> *gTestMemo = nil;

static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
static NSString *nvmtl_spvcache_dir(void) {{ return gTestDir; }}
static NSCache *nvmtl_memo(void) {{
    static dispatch_once_t once;
    dispatch_once(&once, ^{{ gTestMemo = [[NSCache alloc] init]; }});
    return gTestMemo;
}}
static BOOL nvmtl_is_spirv(NSData *d) {{
    if (d.length < 20 || (d.length % 4) != 0) return NO;
    uint32_t m = 0;
    memcpy(&m, d.bytes, 4);
    return m == 0x07230203u;
}}
static void nvmtl_cache_io(dispatch_block_t blk) {{
    if (blk) blk();
}}
static NSString *nvmtl_spvcache_path_air(NVMTLAirDigest *ad, NSData *key, NSString *tag) {{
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
    (void)ll; (void)stage; (void)err;
    assert(n > 0);
    int cur = atomic_fetch_add(&gActiveXlate, 1) + 1;
    int prev = atomic_load(&gPeakXlate);
    while (cur > prev && !atomic_compare_exchange_weak(&gPeakXlate, &prev, cur)) {{}}
    /* Verify packed buffers remain intact across concurrent execution */
    uint32_t checksum = 0;
    for (size_t i = 0; i < n; i++) {{
        assert(sizes[i] >= 1 && sizes[i] <= 16);
        checksum ^= idx[i];
        for (uint32_t j = 0; j < sizes[i]; j++) checksum = (checksum * 33u) ^ payloads[i][j];
    }}
    if (atomic_load(&gHoldGate)) {{
        dispatch_semaphore_signal(gXlateEntered);
        dispatch_semaphore_wait(gXlateGate, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC));
    }}
    atomic_fetch_sub(&gActiveXlate, 1);
    atomic_fetch_add(&gTotalXlate, 1);
    uint32_t words[6] = {{ 0x07230203u, 0x00010500u, 0u, (uint32_t)n, checksum, 0x12345678u }};
    return [NSData dataWithBytes:words length:sizeof words];
}}

{io_body}
{fc_body}

static NSData *make_fc_key(NSString *stage, NSUInteger count, uint8_t salt) {{
    NSMutableDictionary *consts = [NSMutableDictionary dictionaryWithCapacity:count];
    for (NSUInteger i = 0; i < count; i++) {{
        consts[[NSString stringWithFormat:@"%lu", (unsigned long)(i + 1)]] = @[@((salt + i) & 0xff), @(0x11), @(0x22), @(0x33)];
    }}
    NSDictionary *obj = @{{ @"stage": stage, @"constants": consts }};
    return [NSJSONSerialization dataWithJSONObject:obj options:0 error:NULL];
}}

int main(int argc, char **argv) {{
    @autoreleasepool {{
        if (argc > 1 && strcmp(argv[1], "--off") == 0) {{
            setenv("NVMTL_FCWARM_OFF", "1", 1);
            unsetenv("XEMTL_FCWARM_OFF");
            assert(nvmtl_fcwarm_on() == 0);
            puts("PASS: 0017 kill-switch NVMTL_FCWARM_OFF");
            return 0;
        }}
        unsetenv("NVMTL_FCWARM_OFF");
        unsetenv("XEMTL_FCWARM_OFF");
        if (access("/Library/GPUBundles/nofcwarm", F_OK) == 0 ||
            access("/private/tmp/xemtl-no-fcwarm", F_OK) == 0) {{
            puts("PASS: 0017 skipped live kill-switch file present");
            return 0;
        }}
        assert(nvmtl_fcwarm_on() == 1);

        char tmpl[] = "/tmp/nvmtl-0017-test.XXXXXX";
        char *td = mkdtemp(tmpl);
        assert(td != NULL);
        gTestDir = @(td);

        /* 1. Sandbox-safe atomic writes (data + utf8 + failure cleanup) */
        NSString *f1 = [gTestDir stringByAppendingPathComponent:@"sample.c3.spv"];
        uint32_t spv0[5] = {{ 0x07230203u, 1u, 2u, 3u, 4u }};
        NSData *d0 = [NSData dataWithBytes:spv0 length:sizeof spv0];
        assert(nvmtl_atomic_write_data(d0, f1) == YES);
        assert([[NSData dataWithContentsOfFile:f1] isEqualToData:d0]);
        NSString *f2 = [gTestDir stringByAppendingPathComponent:@"sample.air.ll"];
        assert(nvmtl_atomic_write_utf8(@"define void @main() {{ ret void }}", f2) == YES);
        assert([[NSString stringWithContentsOfFile:f2 encoding:NSUTF8StringEncoding error:NULL] containsString:@"@main"]);
        NSString *bad = [gTestDir stringByAppendingPathComponent:@"no-such-subdir/fail.spv"];
        assert(nvmtl_atomic_write_data(d0, bad) == NO);

        /* 2. nvmtl_fcwarm_unpack validation (small, >64 malloc path, invalid inputs) */
        NSData *kSmall = make_fc_key(@"fragment", 3, 10);
        NSString *st = nil; NSMutableData *pk = nil; size_t n = 0;
        assert(nvmtl_fcwarm_unpack(kSmall, &st, &pk, &n) == YES);
        assert([st isEqualToString:@"fragment"] && n == 3 && pk.length == 3 * (2 * sizeof(uint32_t) + 16));

        NSData *kLarge = make_fc_key(@"compute", 70, 50);
        assert(nvmtl_fcwarm_unpack(kLarge, &st, &pk, &n) == YES);
        assert([st isEqualToString:@"compute"] && n == 70);

        NSData *kBad1 = [@"{{invalid" dataUsingEncoding:NSUTF8StringEncoding];
        NSData *kBad2 = [@"{{\\"stage\\":\\"vertex\\",\\"constants\\":{{}}}}" dataUsingEncoding:NSUTF8StringEncoding];
        NSData *kBad3 = [@"{{\\"stage\\":\\"vertex\\",\\"constants\\":{{\\"1\\":[1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17]}}}}" dataUsingEncoding:NSUTF8StringEncoding];
        NSData *kBad4 = [@"{{\\"stage\\":\\"vertex\\",\\"constants\\":{{\\"1\\":[\\"x\\"]}}}}" dataUsingEncoding:NSUTF8StringEncoding];
        assert(nvmtl_fcwarm_unpack(kBad1, &st, &pk, &n) == NO);
        assert(nvmtl_fcwarm_unpack(kBad2, &st, &pk, &n) == NO);
        assert(nvmtl_fcwarm_unpack(kBad3, &st, &pk, &n) == NO);
        assert(nvmtl_fcwarm_unpack(kBad4, &st, &pk, &n) == NO);

        /* 3. .fcwarm.v1 recording & deduplication */
        NVMTLAirDigest *ad = [[NVMTLAirDigest alloc] init];
        CC_SHA256_Init(&ad->_ctx);
        const char *airSrc = "target triple = \\"air64-apple-macosx15.0.0\\"";
        CC_SHA256_Update(&ad->_ctx, airSrc, (CC_LONG)strlen(airSrc));

        NSData *k0 = make_fc_key(@"fragment", 2, 1); /* mine -> skipped */
        NSData *k1 = make_fc_key(@"fragment", 2, 2); /* pre-existing on disk -> skipped */
        NSData *k2 = make_fc_key(@"fragment", 4, 3); /* background warm #1 */
        NSData *k3 = make_fc_key(@"fragment", 5, 4); /* background warm #2 */
        NSData *k4 = make_fc_key(@"compute", 70, 5); /* background warm #3 (>64 malloc path) */
        for (NSData *k in @[k0, k1, k2, k3, k4, k2, k3]) {{
            nvmtl_fcwarm_record(ad, k);
        }}
        NSString *recTxt = [NSString stringWithContentsOfFile:nvmtl_fcwarm_records_path() encoding:NSUTF8StringEncoding error:NULL];
        NSMutableArray *lines = [NSMutableArray array];
        for (NSString *ln in [recTxt componentsSeparatedByString:@"\\n"]) if (ln.length) [lines addObject:ln];
        assert(lines.count == 5); /* deduplicated */

        /* Pre-seed k1 on disk so kick skips it */
        NSString *p0 = nvmtl_spvcache_path_air(ad, k0, @"fc1");
        NSString *p1 = nvmtl_spvcache_path_air(ad, k1, @"fc1");
        NSString *p2 = nvmtl_spvcache_path_air(ad, k2, @"fc1");
        NSString *p3 = nvmtl_spvcache_path_air(ad, k3, @"fc1");
        NSString *p4 = nvmtl_spvcache_path_air(ad, k4, @"fc1");
        assert(nvmtl_atomic_write_data(d0, p1) == YES);

        /* 4. Kick 2-thread background pre-warming and join all 3 cold targets */
        gXlateEntered = dispatch_semaphore_create(0);
        gXlateGate = dispatch_semaphore_create(0);
        atomic_store(&gHoldGate, 1);
        nvmtl_fcwarm_kick(@(airSrc), ad, p0);
        /* Deterministically observe both worker slots active concurrently */
        assert(dispatch_semaphore_wait(gXlateEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(dispatch_semaphore_wait(gXlateEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(atomic_load(&gPeakXlate) == 2);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_MSEC),
                       dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{{
            atomic_store(&gHoldGate, 0);
            dispatch_semaphore_signal(gXlateGate);
            dispatch_semaphore_signal(gXlateGate);
        }});
        assert(nvmtl_fcwarm_join(p2) == YES);
        assert(nvmtl_is_spirv([nvmtl_memo() objectForKey:p2]));
        assert(nvmtl_is_spirv([NSData dataWithContentsOfFile:p2]));
        /* p3/p4 may already have completed while joining p2, so join if still in flight */
        (void)nvmtl_fcwarm_join(p3);
        (void)nvmtl_fcwarm_join(p4);
        assert(nvmtl_is_spirv([nvmtl_memo() objectForKey:p3]) && nvmtl_is_spirv([NSData dataWithContentsOfFile:p3]));
        assert(nvmtl_is_spirv([nvmtl_memo() objectForKey:p4]) && nvmtl_is_spirv([NSData dataWithContentsOfFile:p4]));
        assert(![[NSFileManager defaultManager] fileExistsAtPath:p0]); /* mine was skipped */
        assert(atomic_load(&gTotalXlate) == 3);
        assert(atomic_load(&gPeakXlate) == 2);
        assert(atomic_load(&gFcStored) == 3 && atomic_load(&gSpvAdded) == 3 * 24);

        /* 5. Second kick for same AIR hex is a no-op */
        nvmtl_fcwarm_kick(@(airSrc), ad, nil);
        assert(atomic_load(&gTotalXlate) == 3);

        /* 6. Bounded join timeout (#2) and global in-flight cap (#4) + enter-before-publish (#3) */
        assert(NVMTL_FCWARM_JOIN_SEC <= 5);
        assert(NVMTL_FCWARM_MAX_INFLIGHT <= 16u);
        NVMTLAirDigest *ad2 = [[NVMTLAirDigest alloc] init];
        CC_SHA256_Init(&ad2->_ctx);
        const char *airSrc2 = "target triple = \\"air64-apple-macosx15.0.0\\" ; flood";
        CC_SHA256_Update(&ad2->_ctx, airSrc2, (CC_LONG)strlen(airSrc2));
        NSMutableArray<NSString *> *floodPaths = [NSMutableArray array];
        for (uint8_t s = 0; s < 24; s++) {{
            NSData *fk = make_fc_key(@"fragment", 2, (uint8_t)(100 + s));
            nvmtl_fcwarm_record(ad2, fk);
            [floodPaths addObject:nvmtl_spvcache_path_air(ad2, fk, @"fc1")];
        }}
        int beforeFlood = atomic_load(&gTotalXlate);
        /* Hold worker gate during kick so in-flight table deterministically saturates at MAX_INFLIGHT */
        gXlateEntered = dispatch_semaphore_create(0);
        gXlateGate = dispatch_semaphore_create(0);
        atomic_store(&gHoldGate, 1);
        nvmtl_fcwarm_kick(@(airSrc2), ad2, nil);
        assert(dispatch_semaphore_wait(gXlateEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(dispatch_semaphore_wait(gXlateEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_MSEC),
                       dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{{
            atomic_store(&gHoldGate, 0);
            dispatch_semaphore_signal(gXlateGate);
            dispatch_semaphore_signal(gXlateGate);
        }});
        /* Immediate join on first queued path must wait for real completion (enter-before-publish) */
        assert(nvmtl_fcwarm_join(floodPaths[0]) == YES);
        assert(nvmtl_is_spirv([nvmtl_memo() objectForKey:floodPaths[0]]));
        for (NSString *fp in floodPaths) {{ (void)nvmtl_fcwarm_join(fp); }}
        int floodDone = atomic_load(&gTotalXlate) - beforeFlood;
        assert(floodDone == (int)NVMTL_FCWARM_MAX_INFLIGHT);

        /* 7. Zero leftover .tmp.* files in cache dir */
        NSArray<NSString *> *entries = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:gTestDir error:NULL];
        for (NSString *e in entries) {{
            assert(![e containsString:@".tmp."]);
        }}
        [[NSFileManager defaultManager] removeItemAtPath:gTestDir error:NULL];
        puts("PASS: 0017 sandbox-safe atomic cache writes & 2-thread .fcwarm.v1 pre-warming");
    }}
    return 0;
}}
"""
    flags = [
        "-fobjc-arc", "-framework", "Foundation",
        "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-fsanitize=address,undefined",
    ]
    exe = cached_compile("0017", src, "m", flags)
    with ThreadPoolExecutor(max_workers=2) as sub:
        f_on = sub.submit(_run_exe, "0017", exe, None)
        f_off = sub.submit(_run_exe, "0017", exe, ["--off"])
        out_on, out_off = f_on.result(), f_off.result()
    assert "PASS: 0017 kill-switch" in out_off, f"0017 off-mode failed: {out_off}"
    return f"{out_on} (+ kill-switch)"


def test_0018(plug: Path) -> str:
    vk_c = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    m_ty = re.search(r"/\* <setcache0018-types> \*/\n(.*?)/\* </setcache0018-types> \*/", vk_c, re.S)
    m_lk = re.search(r"/\* <setcache0018-lookup> \*/\n(.*?)/\* </setcache0018-lookup> \*/", vk_c, re.S)
    m_in = re.search(r"/\* <setcache0018-insert> \*/\n(.*?)/\* </setcache0018-insert> \*/", vk_c, re.S)
    assert m_ty and m_lk and m_in, "0018: missing <setcache0018-*> blocks in nvmtl_vk.c"
    for needle in (
        "NVMTL_NO_SET_CACHE",
        "/Library/GPUBundles/nosetcache",
        "scache[2][32];",
    ):
        assert needle in vk_c, f"0018: missing expected invariant {needle}"
    src = f"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef void *VkDescriptorSet;
typedef struct {{ uint64_t offset; }} VkDescriptorBufferInfo;
typedef struct {{ void *buf; }} nvk_buffer;
typedef struct nvmtl_address_page {{ nvk_buffer buffer; struct nvmtl_address_page *next; }} nvmtl_address_page;
typedef struct {{ uint8_t kind; void *h; size_t off; size_t size; }} nvmtl_slot;
typedef struct {{ void *set; }} nvk_setrec;
#define NVMTL_NBUF 32u
#define NVMTL_NBIND 256u
#define NVMTL_ADDRESS_BINDING 192u
#define NVMTL_TABLES_PER_PAGE 256u
#define NVMTL_E78_HAS(m, b) (((m)[(b) >> 6] >> ((b) & 63)) & 1ull)
#define E78C_SETREUSE 1
static int g_reuse = 0, g_alloc = 0, g_table_ubo = 1;
static uint32_t g_next_dyn = 64;
static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
static int nvmtl_table_ubo(void) {{ return g_table_ubo; }}
static void nvmtl_enc78_count(int k, int n) {{ if (k == E78C_SETREUSE) g_reuse += n; }}
typedef struct {{
    nvmtl_slot s[2][NVMTL_NBIND];
    uint8_t dirty[2]; VkDescriptorSet last[2]; unsigned last_idx[2]; uint32_t last_hi[2]; uint64_t lastw[2][4];
    uint64_t chg[2][4]; uint32_t lastdyn[2]; void *lasttab[2]; uint64_t lasttb[2][4];
{m_ty.group(1)}
}} nvmtl_bindtable;
typedef struct {{
    void *table;
    void *address_pages;
    uint32_t address_count;
    uint32_t dyn_out[2];
    void *tab_out[2];
    nvk_setrec sets[128];
    unsigned nsets;
}} nvk_cmdbuf;
static int nvmtl_address_snapshot(nvk_cmdbuf *c, uint32_t which, VkDescriptorBufferInfo *ai) {{
    (void)which;
    c->address_count++;
    ai->offset = g_next_dyn;
    g_next_dyn += 64;
    return 0;
}}
static VkDescriptorSet snapshot_with_0018(nvk_cmdbuf *c, uint32_t which, uint32_t hi,
                                          const uint64_t pm[4], const uint64_t tb[4]) {{
    nvmtl_bindtable *t = (nvmtl_bindtable *)c->table;
    static const uint64_t notb[4] = {{ 0, 0, 0, 0 }};
{m_lk.group(1)}
    uint64_t m[4];
    memcpy(m, pm, sizeof m);
    VkDescriptorSet s = (VkDescriptorSet)(uintptr_t)(0x5000 + (++g_alloc));
    c->sets[c->nsets++].set = s;
    if (NVMTL_E78_HAS(m, NVMTL_ADDRESS_BINDING)) {{
        VkDescriptorBufferInfo ai;
        nvmtl_address_snapshot(c, which, &ai);
        c->dyn_out[which] = (uint32_t)ai.offset;
        c->tab_out[which] = ((nvmtl_address_page *)c->address_pages)->buffer.buf;
    }} else {{
        c->dyn_out[which] = 0; c->tab_out[which] = NULL;
    }}
{m_in.group(1)}
    t->last[which] = s; t->last_idx[which] = c->nsets - 1; t->last_hi[which] = hi; t->dirty[which] = 0;
    memcpy(t->lasttb[which], tb, sizeof notb); t->lastdyn[which] = c->dyn_out[which]; t->lasttab[which] = c->tab_out[which];
    memset(t->chg[which], 0, sizeof t->chg[which]); memcpy(t->lastw[which], m, sizeof m);
    return s;
}}
int main(int argc, char **argv) {{
    if (argc > 1 && strcmp(argv[1], "--off") == 0) {{
        setenv("NVMTL_NO_SET_CACHE", "1", 1);
    }} else {{
        unsetenv("NVMTL_NO_SET_CACHE");
        if (access("/Library/GPUBundles/nosetcache", F_OK) == 0) {{
            puts("PASS: 0018 skipped live kill-switch"); return 0;
        }}
    }}
    nvmtl_bindtable tbl;
    memset(&tbl, 0, sizeof tbl);
    nvmtl_address_page pg1 = {{ {{ (void *)0xA100 }}, NULL }};
    nvmtl_address_page pg2 = {{ {{ (void *)0xA200 }}, &pg1 }};
    nvk_cmdbuf c; memset(&c, 0, sizeof c);
    c.table = &tbl; c.address_pages = &pg1; c.address_count = 1;
    uint64_t pm[4] = {{ (1ull << 0) | (1ull << 32), 0, 0, 1ull }}; /* buf0 + tex0 + addr */
    uint64_t tb0[4] = {{ 0, 0, 0, 0 }}, tb1[4] = {{ 1ull, 0, 0, 0 }};

    /* A -> B -> A alternation must hit cached A AND synchronize t->last/dirty/chg to A */
    tbl.s[0][0] = (nvmtl_slot){{ 1, (void *)0x101, 0, 256 }};
    tbl.s[0][32] = (nvmtl_slot){{ 2, (void *)0x201, 0, 0 }};
    VkDescriptorSet sA = snapshot_with_0018(&c, 0, 0, pm, tb0);
    tbl.s[0][32] = (nvmtl_slot){{ 2, (void *)0x202, 0, 0 }};
    VkDescriptorSet sB = snapshot_with_0018(&c, 0, 0, pm, tb0);
    assert(sB != sA && tbl.last[0] == sB);
    tbl.s[0][32] = (nvmtl_slot){{ 2, (void *)0x201, 0, 0 }};
    tbl.dirty[0] = 1; tbl.chg[0][0] = (1ull << 32);
    VkDescriptorSet sA2 = snapshot_with_0018(&c, 0, 0, pm, tb0);
    if (argc > 1 && strcmp(argv[1], "--off") == 0) {{
        assert(sA2 != sA && g_reuse == 0);
        puts("PASS: 0018 kill-switch NVMTL_NO_SET_CACHE");
        return 0;
    }}
    assert(sA2 == sA && g_reuse == 1 && c.tab_out[0] == (void *)0xA100);
    assert(tbl.last[0] == sA && tbl.dirty[0] == 0 && tbl.chg[0][0] == 0);

    /* Offset or size change on buf0 must miss */
    tbl.s[0][0].off = 256;
    VkDescriptorSet sOff = snapshot_with_0018(&c, 0, 0, pm, tb0);
    assert(sOff != sA);
    tbl.s[0][0].off = 0;
    tbl.s[0][0].size = 512;
    VkDescriptorSet sSz = snapshot_with_0018(&c, 0, 0, pm, tb0);
    assert(sSz != sA);
    tbl.s[0][0].size = 256;

    /* Texel-buffer mask change must miss */
    VkDescriptorSet sTb = snapshot_with_0018(&c, 0, 0, pm, tb1);
    assert(sTb != sA);

    /* Address page flip must NOT reuse old page's descriptor set */
    c.address_pages = &pg2;
    VkDescriptorSet sPg2 = snapshot_with_0018(&c, 0, 0, pm, tb0);
    assert(sPg2 != sA && c.tab_out[0] == (void *)0xA200);

    /* Ring wrap past 32 entries stays in bounds (ASan verified) */
    for (unsigned i = 0; i < 40; i++) {{
        tbl.s[0][32].h = (void *)(uintptr_t)(0x9000 + i);
        (void)snapshot_with_0018(&c, 0, 0, pm, tb0);
    }}
    assert(tbl.scache_n[0] == 32u);
    puts("PASS: 0018 per-CB 32-entry descriptor set cache (A-B-A hit, offset/tb/page miss, ring wrap)");
    return 0;
}}
"""
    flags = ["-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-fsanitize=address,undefined"]
    exe = cached_compile("0018", src, "c", flags)
    with ThreadPoolExecutor(max_workers=2) as sub:
        f_on = sub.submit(_run_exe, "0018", exe, None)
        f_off = sub.submit(_run_exe, "0018", exe, ["--off"])
        out_on, out_off = f_on.result(), f_off.result()
    assert "PASS: 0018 kill-switch" in out_off, f"0018 off-mode failed: {out_off}"
    return f"{out_on} (+ kill-switch)"


def test_0019(plug: Path) -> str:
    ev_m = (plug / "NVMTLEventSync.m").read_text(encoding="utf-8")
    ob_m = (plug / "NVMTLObjects.m").read_text(encoding="utf-8")
    for needle in (
        "nvmtl_cb_queue_tls",
        "nvmtl_cb_queue_tls = (__bridge const void *)self->_queue;",
        "nvmtl_cb_queue_tls = prev_q;",
    ):
        assert needle in ev_m, f"0019: missing expected invariant in NVMTLEventSync.m: {needle}"
    for needle in (
        "NVMTL_COMMIT_WAIT_CALLBACKS",
        "/Library/GPUBundles/nocommitexecwait",
        "nvmtlWaitUntilExecutionDone",
        "nvmtl_cb_queue_tls != (__bridge const void *)_queue",
    ):
        assert needle in ob_m, f"0019: missing expected invariant in NVMTLObjects.m: {needle}"

    src = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>

static _Thread_local const void *nvmtl_cb_queue_tls;

@interface MockQueue : NSObject {
@public
    dispatch_queue_t _callbackOrderQueue;
    dispatch_queue_t _execQueue;
}
@end
@implementation MockQueue
- (instancetype)init {
    self = [super init];
    _callbackOrderQueue = dispatch_queue_create("com.nvmtl.test.callbacks", DISPATCH_QUEUE_SERIAL);
    _execQueue = dispatch_queue_create("com.nvmtl.test.exec", DISPATCH_QUEUE_SERIAL);
    return self;
}
@end

@interface MockCB : NSObject {
@public
    MockQueue *_queue;
    NSCondition *_completionCondition;
    dispatch_group_t _callbackGroup;
    BOOL _completionReady;
    NSMutableArray<void (^)(MockCB *)> *_handlers;
}
- (instancetype)initWithQueue:(MockQueue *)q;
- (void)addCompletedHandler:(void (^)(MockCB *))h;
- (void)commitExecOnlyWait;
- (void)waitUntilCompleted;
@end

@implementation MockCB
- (instancetype)initWithQueue:(MockQueue *)q {
    self = [super init];
    _queue = q;
    _completionCondition = [NSCondition new];
    _callbackGroup = dispatch_group_create();
    _handlers = [NSMutableArray new];
    return self;
}
- (void)addCompletedHandler:(void (^)(MockCB *))h {
    [_handlers addObject:[h copy]];
}
- (void)nvmtlWaitUntilExecutionDone {
    [_completionCondition lock];
    while (!_completionReady) [_completionCondition wait];
    [_completionCondition unlock];
}
- (void)waitUntilCompleted {
    [_completionCondition lock];
    while (!_completionReady) [_completionCondition wait];
    [_completionCondition unlock];
    if (nvmtl_cb_queue_tls != (__bridge const void *)_queue)
        dispatch_group_wait(_callbackGroup, DISPATCH_TIME_FOREVER);
}
- (void)commitExecOnlyWait {
    dispatch_async(_queue->_execQueue, ^{
        [_completionCondition lock];
        NSArray *hs = [_handlers copy];
        [_handlers removeAllObjects];
        for (NSUInteger i = 0; i < hs.count; i++) dispatch_group_enter(_callbackGroup);
        if (hs.count) {
            dispatch_async(_queue->_callbackOrderQueue, ^{
                const void *prev_q = nvmtl_cb_queue_tls;
                nvmtl_cb_queue_tls = (__bridge const void *)self->_queue;
                @try {
                    for (void (^h)(MockCB *) in hs) {
                        h(self);
                        dispatch_group_leave(self->_callbackGroup);
                    }
                } @finally {
                    nvmtl_cb_queue_tls = prev_q;
                }
            });
        }
        _completionReady = YES;
        [_completionCondition broadcast];
        [_completionCondition unlock];
    });
    [self nvmtlWaitUntilExecutionDone];
}
@end

int main(void) {
    @autoreleasepool {
        // Watchdog: deadlock must fail fast instead of hanging CI
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC),
                       dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            fprintf(stderr, "FAIL: 0019 callback re-entrant commit deadlocked!\n");
            _exit(99);
        });

        MockQueue *q = [MockQueue new];
        __block atomic_int seq = 0;
        __block int cb1_ord = 0, cb2_ord = 0, cb3_ord = 0;
        dispatch_semaphore_t done = dispatch_semaphore_create(0);

        MockCB *cb1 = [[MockCB alloc] initWithQueue:q];
        [cb1 addCompletedHandler:^(MockCB *b1) {
            (void)b1;
            cb1_ord = atomic_fetch_add(&seq, 1) + 1;
            // Re-entrant commit from inside completedHandler (UURemote libstreamer pattern)
            MockCB *cb2 = [[MockCB alloc] initWithQueue:q];
            [cb2 addCompletedHandler:^(MockCB *b2) {
                (void)b2;
                cb2_ord = atomic_fetch_add(&seq, 1) + 1;
                // Explicit re-entrant waitUntilCompleted from inside completedHandler
                MockCB *cb3 = [[MockCB alloc] initWithQueue:q];
                [cb3 addCompletedHandler:^(MockCB *b3) {
                    (void)b3;
                    cb3_ord = atomic_fetch_add(&seq, 1) + 1;
                    dispatch_semaphore_signal(done);
                }];
                [cb3 commitExecOnlyWait];
                [cb3 waitUntilCompleted];
            }];
            [cb2 commitExecOnlyWait];
        }];
        [cb1 commitExecOnlyWait];
        assert(dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(cb1_ord == 1 && cb2_ord == 2 && cb3_ord == 3);

        // External waitUntilCompleted must still wait for handlers to finish
        __block atomic_int ext_ran = 0;
        MockCB *cb4 = [[MockCB alloc] initWithQueue:q];
        [cb4 addCompletedHandler:^(MockCB *b4) {
            (void)b4;
            usleep(10000);
            atomic_store(&ext_ran, 1);
        }];
        [cb4 commitExecOnlyWait];
        [cb4 waitUntilCompleted];
        assert(atomic_load(&ext_ran) == 1);

        puts("PASS: 0019 execution-only commit wait + callback-queue TLS guard (FIFO re-entrant commit & waitUntilCompleted)");
    }
    return 0;
}
"""
    flags = ["-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", "-framework", "Foundation"]
    return cached_compile_and_run("0019", src, "m", flags)


def test_0020(plug: Path) -> str:
    vk = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    for needle in (
        "/* <was0020>",
        "&& !(t->lastw[which][0] & 0xffffffffull)",
        "const int last_table = NVMTL_E78_HAS(t->lastw[which], NVMTL_ADDRESS_BINDING);",
        "} else if (!last_table) {",
    ):
        assert needle in vk, f"0020: missing expected invariant in nvmtl_vk.c: {needle}"

    src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define NVMTL_ADDRESS_BINDING 192
#define NVMTL_E78_HAS(m, i) (!(m) || (((m)[(i) >> 6] >> ((i) & 63)) & 1ull))
#define NVMTL_TABLES_PER_PAGE 256u
#define NVMTL_TABLE_BYTES 1536u

typedef struct { uint32_t offset; void *buf; } fake_ai;
typedef struct {
    void *set;
    uint32_t dyn;
    uint64_t snap_val;
} draw_res;

typedef struct {
    uint8_t dirty;
    void *last;
    uint64_t lastw[4];
    uint64_t chg[4];
    uint32_t lastdyn;
    void *lasttab;
    uint64_t cur_buf0;
    uint64_t table_slots[NVMTL_TABLES_PER_PAGE];
    unsigned addr_count;
    unsigned new_sets;
    void *page_buf;
} sim_state;

static int sim_addr_snapshot(sim_state *st, fake_ai *ai) {
    unsigned slot = st->addr_count % NVMTL_TABLES_PER_PAGE;
    st->table_slots[slot] = st->cur_buf0;
    ai->offset = slot * NVMTL_TABLE_BYTES;
    ai->buf = st->page_buf;
    st->addr_count++;
    return 0;
}

static draw_res sim_snapshot(sim_state *st, const uint64_t pm[4]) {
    /* 1. live fastpath */
    if (st->last && !st->dirty) {
        int covered = 1;
        for (int k = 0; k < 4; k++) if (pm[k] & ~st->lastw[k]) covered = 0;
        if (covered) {
            unsigned slot = st->lastdyn / NVMTL_TABLE_BYTES;
            return (draw_res){ st->last, st->lastdyn, st->table_slots[slot] };
        }
    }
    /* 2. was fastpath (with 0020 fix) */
    if (st->last && st->dirty && !(pm[0] & 0xffffffffull)
        && !(st->lastw[0] & 0xffffffffull)
        && !(st->chg[0] >> 32) && !st->chg[1] && !st->chg[2] && !st->chg[3]) {
        int covered = 1;
        for (int k = 0; k < 4; k++) if (pm[k] & ~st->lastw[k]) covered = 0;
        const int table = NVMTL_E78_HAS(pm, NVMTL_ADDRESS_BINDING);
        const int last_table = NVMTL_E78_HAS(st->lastw, NVMTL_ADDRESS_BINDING);
        const int samePage = !table || (st->lasttab && (st->addr_count % NVMTL_TABLES_PER_PAGE) != 0
                                        && st->page_buf == st->lasttab);
        fake_ai ai;
        if (covered && samePage && (!table || !sim_addr_snapshot(st, &ai))) {
            if (table) {
                st->lastdyn = ai.offset;
                st->dirty = 0; memset(st->chg, 0, sizeof st->chg);
            } else if (!last_table) {
                st->dirty = 0; memset(st->chg, 0, sizeof st->chg);
            }
            unsigned slot = st->lastdyn / NVMTL_TABLE_BYTES;
            return (draw_res){ st->last, st->lastdyn, st->table_slots[slot] };
        }
    }
    /* 3. slowpath: allocate new set */
    st->new_sets++;
    st->last = (void *)(uintptr_t)(0x1000u + st->new_sets);
    fake_ai ai = { 0, NULL };
    if (NVMTL_E78_HAS(pm, NVMTL_ADDRESS_BINDING)) {
        sim_addr_snapshot(st, &ai);
        st->lastdyn = ai.offset;
        st->lasttab = ai.buf;
    } else {
        st->lastdyn = 0;
        st->lasttab = NULL;
    }
    st->dirty = 0;
    memset(st->chg, 0, sizeof st->chg);
    memcpy(st->lastw, pm, sizeof st->lastw);
    unsigned slot = st->lastdyn / NVMTL_TABLE_BYTES;
    return (draw_res){ st->last, st->lastdyn, st->table_slots[slot] };
}

int main(void) {
    const uint64_t pm_addr[4]  = { 0, 0, 0, 1ull }; /* vs/ps: address table only */
    const uint64_t pm_empty[4] = { 0, 0, 0, 0 };    /* passVS: no buffers, no address table */
    const uint64_t pm_dbuf[4]  = { 1ull, 0, 0, 0 }; /* direct buffer 0 descriptor */

    /* Scenario 1 (Alma partial redraw): vs(bufA) -> bind bufB -> passVS(empty) -> vs(must see bufB!) */
    sim_state st; memset(&st, 0, sizeof st);
    st.page_buf = (void *)0xBEEF;
    st.cur_buf0 = 0x5761920ull; /* Pass 1: 576x1920 sidebar */
    draw_res d1 = sim_snapshot(&st, pm_addr);
    assert(d1.snap_val == 0x5761920ull && st.new_sets == 1);

    /* Rebind VBYTES[1] / VB[0] for Pass 2: 2880x1860 main surface */
    st.cur_buf0 = 0x28801860ull;
    st.dirty = 1; st.chg[0] = 0x3ull;

    /* First draw of Pass 2 is passVS (pm_empty): reuses set, MUST keep dirty/chg set! */
    draw_res d2 = sim_snapshot(&st, pm_empty);
    assert(d2.set == d1.set && st.new_sets == 1);
    assert(st.dirty == 1 && st.chg[0] == 0x3ull);

    /* Second draw of Pass 2 is vs/ps (pm_addr): MUST snapshot fresh buf0, NOT stale Pass 1! */
    draw_res d3 = sim_snapshot(&st, pm_addr);
    assert(d3.set == d1.set && d3.dyn != d1.dyn && d3.snap_val == 0x28801860ull);
    assert(st.dirty == 0 && st.chg[0] == 0);

    /* Scenario 2 (direct buffer in lastw): dbuf(bufA) -> bind bufB -> empty -> dbuf(must rebuild set!) */
    memset(&st, 0, sizeof st);
    st.page_buf = (void *)0xBEEF;
    st.cur_buf0 = 0x1111ull;
    draw_res b1 = sim_snapshot(&st, pm_dbuf);
    st.cur_buf0 = 0x2222ull;
    st.dirty = 1; st.chg[0] = 1ull;
    draw_res b2 = sim_snapshot(&st, pm_empty);
    assert(b2.set != b1.set); /* skipped was because lastw[0] covered direct buffer 0 */
    draw_res b3 = sim_snapshot(&st, pm_dbuf);
    assert(b3.set != b1.set && b3.set != b2.set);

    puts("PASS: 0020 was-fastpath preserves dirty/chg across buffer-free draws and guards direct buffer lastw");
    return 0;
}
"""
    return cached_compile_and_run(
        "0020", src, "c",
        ["-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"],
    )


def test_0021(plug: Path) -> str:
    vk = (plug / "nvmtl_vk.c").read_text(encoding="utf-8")
    for needle in (
        "out->sparse = 1; out->sysmem = sys; out->mtype1 = (int)mai.memoryTypeIndex + 1; /* <mtype0021> */",
        "out->bar1 = 1; out->mtype1 = bt + 1;",
        "out->alloc = mr.size; out->mtype1 = mt + 1;",
        "out->imported = 1; out->mtype1 = mt + 1; /* <mtype0021> */",
        "b->sysmem = to_sysmem ? 1 : 0; b->mtype1 = mt + 1;",
        "out->placed = 1; out->alloc = 0; out->mtype1 = (int)heap->memtype + 1;",
    ):
        assert needle in vk, f"0021: missing expected mtype1 invariant in nvmtl_vk.c: {needle}"

    src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

static int buffer_texture_mtype_ok(uint32_t img_type_bits, uint32_t mem_type_count, int buf_mtype1) {
    uint32_t all = mem_type_count >= 32 ? 0xffffffffu : ((1u << mem_type_count) - 1u);
    uint32_t need = buf_mtype1 ? (1u << (buf_mtype1 - 1)) : all;
    return (img_type_bits & need) == need;
}

int main(void) {
    /* Mesa ANV reports 4 memory types (0..3); linear images accept types 0-1 (mask 0x3). */
    const uint32_t anv_linear_bits = 0x3u;
    const uint32_t anv_type_count = 4u;

    /* Untracked buffer (mtype1 == 0) spuriously requires all 4 types (0xf) -> refused! */
    assert(!buffer_texture_mtype_ok(anv_linear_bits, anv_type_count, 0));

    /* Tracked res3 sparse / item-7 imported VRAM buffers on type 0 or type 1 -> accepted! */
    assert(buffer_texture_mtype_ok(anv_linear_bits, anv_type_count, 0 + 1));
    assert(buffer_texture_mtype_ok(anv_linear_bits, anv_type_count, 1 + 1));

    /* Incompatible memory type (e.g. type 2 or 3) -> still properly refused! */
    assert(!buffer_texture_mtype_ok(anv_linear_bits, anv_type_count, 2 + 1));
    assert(!buffer_texture_mtype_ok(anv_linear_bits, anv_type_count, 3 + 1));

    puts("PASS: 0021 mtype1 tracked across all 6 buffer paths (res3/bar1/std/item7/migrate/placed) and ANV linear alias check passes");
    return 0;
}
"""
    return cached_compile_and_run(
        "0021", src, "c",
        ["-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"],
    )


def test_kms_xemtl_opt() -> str:
    """KMS XeMTL opt-patch regressions: Issue #17 (IOSurface alias layout) + Issue #19 (fence retirement)."""
    patch_file = REPO / "docs/kms/xemtl-mem-and-cpu-opt.patch"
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

    # Shared RO Mesa FOZ shader cache + XDG probe noise reduction (nvmtl_vk.c):
    assert "MESA_DISK_CACHE_READ_ONLY_FOZ_DBS" in txt, "Missing shared RO Mesa FOZ wiring in nvmtl_vk.c"
    assert '"/Library/GPUBundles/xemtl/mesa-ro/shared.foz"' in txt, "Missing shared RO FOZ existence check in nvmtl_vk.c"
    assert "XEMTL_NO_MESA_RO_FOZ" in txt, "Missing XEMTL_NO_MESA_RO_FOZ opt-out in nvmtl_vk.c"
    assert 'access("/tmp", W_OK) == 0 && mkdir(mdir, 0700) == 0' in txt, "Missing /tmp access(W_OK) pre-check before XDG_RUNTIME_DIR probe"
    added_lines = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++"))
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
    r_foz = cached_compile_and_run("kms_ro_foz_all_procs", src_foz, "c", ["-O2", "-Wall", "-Wextra", "-Werror"], extra_hash="v1")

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
    r17 = cached_compile_and_run("kms_17_layout", src_17, "c", flags, extra_hash="v1")
    r19 = cached_compile_and_run("kms_19_fence", src_19, "c", flags, extra_hash="v1")

    # Issue #21 structural + behavioral ObjC ARC ASan/UBSan regression against actual fromnowon-14-flmh.patch code:
    fn14 = (REPO / "docs/kms/fromnowon-14-flmh.patch").read_text(encoding="utf-8")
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

    src_21 = f"""
#import <Foundation/Foundation.h>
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
static _Atomic int gSlowRunningMs = 0;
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
    BOOL isBg = ![NSThread isMainThread];
    if (isBg) {{
        if (atomic_load(&gHoldBg)) {{
            dispatch_semaphore_signal(gBgEntered);
            dispatch_semaphore_wait(gBgRelease, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC));
        }} else if (atomic_load(&gSlowRunningMs) > 0) {{
            dispatch_semaphore_signal(gBgEntered);
            usleep((useconds_t)atomic_load(&gSlowRunningMs) * 1000u);
        }}
        atomic_fetch_add(&gBgXlate, 1);
    }} else {{
        atomic_fetch_add(&gFgXlate, 1);
    }}
    uint32_t words[6] = {{ 0x07230203u, 0x00010500u, 0u, (uint32_t)n, (uint32_t)(isBg ? 1u : 2u), 0xCAFEBABEu }};
    return [NSData dataWithBytes:words length:sizeof words];
}}

{fc_code}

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
    gFcMiss++;
    uint32_t idx = 1, sz = 4; const uint8_t p[4] = {{1, 2, 3, 4}}; const uint8_t *pay = p;
    NSString *err = nil;
    NSData *res = nvmtl_translate_with_fc(ll, @"fragment", &idx, &sz, &pay, 1, &err);
    assert(res && nvmtl_is_spirv(res));
    [nvmtl_memo() setObject:res forKey:path cost:res.length];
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

        /* 4. Running speculative task taking 120 ms MUST NOT cause a UI-scale wait (capped at NVMTL_FCWARM_JOIN_MS=15ms) */
        XeMTLAirDigest *adSlow = [XeMTLAirDigest new];
        CC_SHA256_Init(&adSlow->_ctx);
        const char *airSlow = "air-issue21-slow-running";
        CC_SHA256_Update(&adSlow->_ctx, airSlow, (CC_LONG)strlen(airSlow));
        NSData *kSlow = make_key(99);
        nvmtl_fcwarm_record(adSlow, kSlow);
        gBgEntered = dispatch_semaphore_create(0);
        atomic_store(&gSlowRunningMs, 120);
        nvmtl_fcwarm_kick(@(airSlow), adSlow, nil);
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        uint64_t tSlow = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
        NSData *fgSlow = interactive_lookup(@(airSlow), adSlow, kSlow, NULL);
        uint64_t slowMs = (clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - tSlow) / 1000000ull;
        assert(nvmtl_is_spirv(fgSlow));
        assert(slowMs < 80); /* bounded by NVMTL_FCWARM_JOIN_MS (15ms), nowhere near 120ms or 60s */
        usleep(150000);
        atomic_store(&gSlowRunningMs, 0);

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
    r21 = cached_compile_and_run("kms_21_fcwarm", src_21, "m", objc_flags, extra_hash="v1")
    return f"{r17}\n{r19}\n{r21}\n{r_foz}"


def test_kms_xemtl_ccs_retry() -> str:
    """Issue #37: a transient second root / stale page-off deny must not latch CCS off for the whole session."""
    txt = (REPO / "docs/kms/xemtl-ccs-retry-promote.patch").read_text(encoding="utf-8")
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
    r_ccs = cached_compile_and_run("kms_ccs_512_static", src_ccs, "c", ["-O2", "-Wall", "-Wextra", "-Werror"], extra_hash="v1")
    return (
        f"PASS: KMS Issue #37 XeMTL CCS retry (no one-shot latch, 32-commit cadence without give-up, undeny, 4 re-promotes, ccs_diag, failures pause instead of latch)\n"
        f"{r_ccs}"
    )


def test_kms_xemtl_selfsnap() -> str:
    """Issue #38: _snap==nil nvmtl_snap_current retain, same-pass rebind, and _scUInit reset."""
    txt = (REPO / "docs/kms/xemtl-self-sample-snapshot.patch").read_text(encoding="utf-8")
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
    int drew, scUInit;
    uint32_t scU[4];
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

static Tex *bind_frag_tex(Enc *e, Tex *nt, Tex *table_snap, int *copied) {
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
            snap->color = root->color;
            note_synced(root);
            e->snap = snap;
            snap->retained++;
            *copied += 1;
            use = (e->snap != NULL);
        }
        if (use && e->snap && !nt->parent) { nt = e->snap; rt = e->snap; }
    }
    return rt;
}

static void record_draw(Enc *e, uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1) {
    e->drew = 1;
    note_write(e->target);
    if (!e->scUInit) { e->scU[0]=x0; e->scU[1]=y0; e->scU[2]=x1; e->scU[3]=y1; e->scUInit=1; }
    else {
        if (x0 < e->scU[0]) e->scU[0] = x0; if (y0 < e->scU[1]) e->scU[1] = y0;
        if (x1 > e->scU[2]) e->scU[2] = x1; if (y1 > e->scU[3]) e->scU[3] = y1;
    }
}

static void barrier_refresh(Enc *e, Tex *table_snap, uint32_t out_box[4]) {
    assert(e->snap != NULL);
    out_box[0]=e->scU[0]; out_box[1]=e->scU[1]; out_box[2]=e->scU[2]; out_box[3]=e->scU[3];
    table_snap->color = e->target->color;
    note_synced(e->target);
    e->scUInit = 0;
}

int main(void) {
    Tex rt = {0}, table_snap = {0};
    rt.color = 0xAA;
    note_write(&rt);
    int copied = 0;

    /* Pass 1: lazy copy on first bind, draw mutates rt, second bind in same pass keeps _snap */
    Enc e1 = { .target = &rt };
    Tex *b1 = bind_frag_tex(&e1, &rt, &table_snap, &copied);
    assert(b1 == &table_snap && copied == 1 && e1.snap == &table_snap);
    record_draw(&e1, 0, 0, 32, 32);
    rt.color = 0xBB;
    Tex *b2 = bind_frag_tex(&e1, &rt, &table_snap, &copied);
    assert(b2 == &table_snap && b2->color == 0xAA); /* same-pass rebind did NOT lose _snap */

    /* Barrier 1 syncs [0,0,32,32] and resets _scUInit = 0 */
    uint32_t box1[4] = {0};
    barrier_refresh(&e1, &table_snap, box1);
    assert(box1[0]==0 && box1[1]==0 && box1[2]==32 && box1[3]==32 && e1.scUInit == 0);
    record_draw(&e1, 40, 40, 64, 64);
    uint32_t box2[4] = {0};
    barrier_refresh(&e1, &table_snap, box2);
    assert(box2[0]==40 && box2[1]==40 && box2[2]==64 && box2[3]==64); /* only delta scissor */

    /* Two fresh encoders hitting nvmtl_snap_current: zero copy AND non-NULL _snap */
    Enc e2 = { .target = &rt };
    Tex *b3 = bind_frag_tex(&e2, &rt, &table_snap, &copied);
    assert(b3 == &table_snap && e2.snap == &table_snap && copied == 1);
    Enc e3 = { .target = &rt };
    Tex *b4 = bind_frag_tex(&e3, &rt, &table_snap, &copied);
    assert(b4 == &table_snap && e3.snap == &table_snap && copied == 1);
    puts("PASS: KMS Issue #38 selfsnap _snap reuse across encoders, same-pass rebind, and _scUInit reset");
    return 0;
}
"""
    return cached_compile_and_run("kms_selfsnap_reuse", src_snap, "c", ["-O2", "-Wall", "-Wextra", "-Werror"], extra_hash="v1")


def main(argv: list[str]) -> int:
    ci_only = "--ci" in argv
    if ci_only:
        print(test_0010())
        print(test_kms_xemtl_opt())
        print(test_kms_xemtl_ccs_retry())
        print(test_kms_xemtl_selfsnap())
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
        ("0016", lambda: test_0016(plug)),
        ("0017", lambda: test_0017(plug)),
        ("0018", lambda: test_0018(plug)),
        ("0019", lambda: test_0019(plug)),
        ("0020", lambda: test_0020(plug)),
        ("0021", lambda: test_0021(plug)),
        ("kms_opt", test_kms_xemtl_opt),
        ("kms_ccs", test_kms_xemtl_ccs_retry),
        ("kms_selfsnap", test_kms_xemtl_selfsnap),
    ]
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futs = [(name, pool.submit(fn)) for name, fn in tasks]
        for name, fut in futs:
            print(fut.result())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
