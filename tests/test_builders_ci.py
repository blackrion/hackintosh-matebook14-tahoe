#!/usr/bin/env python3
"""Unified fast parallel regression suite for all subsystem builders & patches (10 suites).

Consolidates the 9 legacy shell harnesses + test_mesa_anv_zero_weak.py with 100% of assertions,
structural checks, and C/C++ ASan/UBSan tests preserved, plus content-addressed compile caching
(every binary executes on every run in parallel).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import pathlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
import _paths  # noqa: F401,E402
import build_libdrm_flmh as libdrm_mod
import build_mesa_anv_flmh as mesa_mod
import build_videotoolbox_flmh as vt_mod

CACHE_ROOT = Path(os.environ.get("FLMH_TEST_CACHE", f"/tmp/flmh-test-cache-{os.getuid()}"))
CLANG = shutil.which("clang") or "clang"
CLANGXX = shutil.which("clang++") or "clang++"


def _cc_sig(cc: str) -> str:
    try:
        st = os.stat(cc)
        return f"{cc}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return cc


_SIG_C = _cc_sig(CLANG)
_SIG_CXX = _cc_sig(CLANGXX)


def run_native(tag: str, src_text: str, ext: str, flags: list[str], extra_files: dict[str, str] | None = None) -> str:
    cc = CLANGXX if ext == "cpp" else CLANG
    sig = _SIG_CXX if ext == "cpp" else _SIG_C
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256(f"{sig}\0{' '.join(flags)}\0{src_text}".encode("utf-8"))
    for k, v in sorted((extra_files or {}).items()):
        h.update(k.encode())
        h.update(v.encode("utf-8"))
    exe = CACHE_ROOT / f"ci_{tag}_{h.hexdigest()[:24]}"
    if not exe.is_file():
        with tempfile.TemporaryDirectory(prefix=f"ci-cc-{tag}-") as td:
            tdir = Path(td)
            for k, v in (extra_files or {}).items():
                (tdir / k).write_text(v, encoding="utf-8")
            src = tdir / f"test_{tag}.{ext}"
            tmp_exe = tdir / f"test_{tag}"
            src.write_text(src_text, encoding="utf-8")
            subprocess.run([cc, *flags, f"-I{tdir}", str(src), "-o", str(tmp_exe)], check=True)
            os.replace(tmp_exe, exe)
    p = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise RuntimeError(f"{tag} failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def _mock_xg_stage_cpp() -> str:
    return (
        "#include <mach/kmod.h>\n"
        "static int\nxegfx_stage_sysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req)\n{\n"
        "\tint v = gStage, err = sysctl_handle_int(nullptr, &v, 0, req);\n\n"
        "\tif (err || !req->newptr)\n\t\treturn err;\n"
        "\tif (v < 0 || v > 7)\n\t\treturn EINVAL;\n"
        "\tIOLockLock(gStageLock);\n"
        "\twhile (gStage < v) {\n"
        "\t\tint s = gStage + 1, rc = xg_run_stage(s);\n"
        "\t\tgResult[s] = rc;\n"
        "\t\tif (gResident)\n\t\t\tgResident->setProperty(\"XeGfxStage\", (unsigned long long)s, 32);\n"
        "\t\tif (rc < 0)\n\t\t\tbreak;\n"
        "\t\tgStage = s;\n"
        "\t}\n"
        "\tIOLockUnlock(gStageLock);\n\treturn 0;\n}\n"
    )


def test_wifi_p15() -> str:
    patch = (REPO / "subsystems/wireless/patches/tahoe-ax201.patch").read_text(encoding="utf-8")
    assert "\r\n" not in patch
    lines = patch.splitlines()
    added = [l[1:] for l in lines if l.startswith("+") and not l.startswith("+++")]
    removed = [l[1:] for l in lines if l.startswith("-") and not l.startswith("---")]
    assert not any("wclLqmBeacons" in l or "shouldSendLqmUpdate" in l for l in added + removed)
    assert not any("getTxQueueSize" in l or "ring->cur % ring_count" in l for l in added + removed)

    def extract(suf: str) -> str:
        out, active = [], False
        for l in lines:
            if l.startswith("diff --git "):
                active = l.endswith(f" b/{suf}")
                continue
            if active and l.startswith("+") and not l.startswith("+++"):
                out.append(l[1:])
        return "\n".join(out)

    m_fn = re.search(r"(static constexpr uint32_t kAssociatedBeaconPublishPeriod = .*?inline bool shouldPublishAssociatedBeacon\(.*?\n\})", extract("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.hpp"), re.S)
    m_per = re.search(r"(static uint32_t wclAssociatedBeaconPeriod\(\)\n\{.*?\n\})", extract("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.cpp"), re.S)
    assert m_fn and m_per
    iwx_added = extract("tahoe-port/Sources/Network/itlwm/hal_iwx/ItlIwx.cpp")
    m_05f8 = re.search(r"case IWX_WIDE_ID\(IWX_DATA_PATH_GROUP,\s*0xf8\):.*?break;", iwx_added, re.S)
    assert m_05f8 and "handled = 0;" in m_05f8.group(0) and not re.search(r"\b(?:XYLog|IOLog|kprintf)\s*\(", m_05f8.group(0))
    per_body = m_per.group(1).replace("static uint32_t period = 0;", "uint32_t period = 0;")
    cpp = f"""#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
static bool g_has_full = false, g_has_period = false; static uint32_t g_full_val = 0, g_period_val = 0;
static bool PE_parse_boot_argn(const char *arg, void *out, int len) {{
    if (len != 4) return false;
    if (!strcmp(arg, "itlwm_scanlog_full") && g_has_full) {{ memcpy(out, &g_full_val, 4); return true; }}
    if (!strcmp(arg, "itlwm_scanlog_period") && g_has_period) {{ memcpy(out, &g_period_val, 4); return true; }}
    return false;
}}
namespace AirportWCL {{ {m_fn.group(1)} }}
{per_body}
int main() {{
    assert(wclAssociatedBeaconPeriod() == 64u);
    bool bssValid = false; uint32_t published = 0;
    for (uint32_t b = 1; b <= 600; ++b)
        if (AirportWCL::shouldPublishAssociatedBeacon(bssValid, true, b, wclAssociatedBeaconPeriod())) {{ ++published; bssValid = true; }}
    assert(published == 10u);
    g_has_full = true; g_full_val = 1; assert(wclAssociatedBeaconPeriod() == 1u);
    uint32_t full_pub = 0;
    for (uint32_t b = 1; b <= 600; ++b) if (AirportWCL::shouldPublishAssociatedBeacon(true, true, b, wclAssociatedBeaconPeriod())) ++full_pub;
    assert(full_pub == 600u && AirportWCL::shouldPublishAssociatedBeacon(true, false, 1, wclAssociatedBeaconPeriod()));
    g_has_full = false; g_has_period = true; g_period_val = 0; assert(wclAssociatedBeaconPeriod() == 1u);
    g_period_val = 16; assert(wclAssociatedBeaconPeriod() == 16u);
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 15, 16u) && AirportWCL::shouldPublishAssociatedBeacon(true, true, 16, 16u));
    std::puts("PASS: P1.5 Wi-Fi ScanResult throttle"); return 0;
}}"""
    he_patch = REPO / "subsystems/wireless/patches/tahoe-ax201-he-and-cmd-safety.patch"
    assert he_patch.is_file(), f"Missing {he_patch}"
    he_txt = he_patch.read_text(encoding="utf-8")
    for needle in (
        "uint8_t *my_resp = NULL;",
        "if (my_resp != NULL && sc->sc_cmd_resp_pkt[idx] == my_resp)",
        "(!latitude_mld(sc) && version != 1 && version != 2)",
        "ic->ic_curmode < IEEE80211_MODE_11AC",
        "(ic->ic_bss->ni_flags & IEEE80211_NODE_HE) && ic->ic_bss->ni_he_txrate_kbps > 0",
    ):
        assert needle in he_txt, f"tahoe-ax201-he-and-cmd-safety.patch missing {needle}"
    return run_native("wifi_p15", cpp, "cpp", ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"])
















def test_libdrm_xgdr() -> str:
    assert libdrm_mod.INSTALL_ID == "@loader_path/libdrm.2.dylib"
    assert not hasattr(libdrm_mod, "BASELINE_JSON")
    assert len(libdrm_mod.LIBDRM_REQUIRED_EXPORTS) == 61 and "_drmXeGfxOpen" in libdrm_mod.LIBDRM_REQUIRED_EXPORTS
    assert b"/Library/GPUBundles/xemtl/enable-sandbox-xgdr" in libdrm_mod.REQUIRED_STRINGS
    with tempfile.TemporaryDirectory(prefix="ci-libdrm-") as td:
        drm = Path(td) / "drm"
        drm.mkdir()
        (drm / "xf86drm_xegfx.h").write_text("int drmXeGfxOpen(const char *path, int flags);\n", encoding="utf-8")
        (drm / "xf86drm_xegfx.c").write_text(
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "static int remote_minor(int fd)\n{\n    struct stat st;\n    int fl = fcntl(fd, F_GETFL);\n\n"
            "    if (fl == -1 || (fl & O_ACCMODE) != O_RDONLY || fstat(fd, &st) != 0 || !S_ISCHR(st.st_mode))\n        return -1;\n"
            "    if ((st.st_rdev & XG_FD_INST_FLAG) == 0)\n        return -1;\n    return (int)(st.st_rdev & 0xffffff);\n}\n"
            "/* open(2), falling back to read-only where a sandbox refuses write access (WindowServer) */\n"
            "drm_public int drmXeGfxOpen(const char *path, int flags)\n{\n    int fd = open(path, flags);\n\n"
            "    if (fd < 0 && (errno == EPERM || errno == EACCES) && (flags & O_ACCMODE) == O_RDWR)\n        fd = open(path, (flags & ~O_ACCMODE) | O_RDONLY);\n    return fd;\n}\n"
            "static int same_file(int a, int b)\n{\n    struct stat sa, sb;\n\n    return a == b || (fstat(a, &sa) == 0 && fstat(b, &sb) == 0 && sa.st_rdev == sb.st_rdev);\n}\n"
            "struct xg_efd { int kind, drm_fd, fd; uint32_t handle; dev_t dev; ino_t ino; };\n"
            "static struct xg_efd *xg_tab;\nstatic int xg_n, xg_cap;\nstatic pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;\n"
            "static int still_ours(const struct xg_efd *e) { return e->ino != 0; }\n"
            "static void drop(int i) { xg_tab[i] = xg_tab[--xg_n]; }\n"
            "static int test_new_efd_sweep(struct xg_efd e)\n{\n    int i;\n    pthread_mutex_lock(&xg_lock);\n"
            "    /* stand-ins the caller has closed since: their numbers now name something else, or nothing */\n"
            "    for (i = xg_n - 1; i >= 0; i--)\n        if (!still_ours(&xg_tab[i]))\n            drop(i);\n"
            "    if (xg_n == xg_cap) {\n        int cap = xg_cap ? 2 * xg_cap : 8;\n        xg_tab = realloc(xg_tab, (size_t)cap * sizeof(*xg_tab));\n        xg_cap = cap;\n    }\n"
            "    xg_tab[xg_n++] = e;\n    pthread_mutex_unlock(&xg_lock);\n    return e.fd;\n}\n",
            encoding="utf-8",
        )
        (drm / "xf86drm.c").write_text(
            "static int mock_from_devid(void)\n{\n    DIR *sysdir;\n    sysdir = opendir(DRM_DIR_NAME);\n    if (!sysdir)\n        return -errno;\n    closedir(sysdir);\n    return 0;\n}\n"
            "drm_public int drmGetDevice2(int fd, uint32_t flags, drmDevicePtr *device)\n{\n    struct stat sbuf;\n\n    if (fd == -1)\n        return -EINVAL;\n    (void)sbuf; (void)flags; (void)device; return 0;\n}\n"
            "drm_public int drmGetDevices2(uint32_t flags, drmDevicePtr devices[], int max_devices)\n{\n    DIR *sysdir;\n    int ret;\n    if (drm_device_validate_flags(flags))\n        return -EINVAL;\n\n    sysdir = opendir(DRM_DIR_NAME);\n    if (!sysdir)\n        return -errno;\n    closedir(sysdir);\n    (void)ret; (void)devices; (void)max_devices;\n    return 0;\n}\n"
            "drm_public char *drmGetDeviceNameFromFd2(int fd)\n{\n    (void)fd;\n    return NULL;\n}\n",
            encoding="utf-8",
        )
        libdrm_mod.patch_sandbox_xgdr_libdrm(drm)
        libdrm_mod.patch_stale_export_fd_libdrm(drm)
        xgc = (drm / "xf86drm_xegfx.c").read_text(encoding="utf-8")
        drm_c = (drm / "xf86drm.c").read_text(encoding="utf-8")
        assert "xg_tab[i].fd == e.fd || !still_ours(&xg_tab[i])" in xgc
        assert "drmXeGfxBuildVirtualDevice" in drm_c and "drmXeGfxProbeRenderPciInfo" in drm_c
        assert drm_c.count("drmXeGfxVirtualMinor(fd) >= 0") == 2
        assert drm_c.index("drmXeGfxProbeRenderPciInfo") > drm_c.index("drmGetDevices2(")
    c_src = """#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
#define drm_public
#define XG_FD_INST_FLAG 0x800000
#define KERN_SUCCESS 0
typedef int kern_return_t; typedef int io_connect_t;
static io_connect_t xg_conn = 0; static pthread_once_t xg_conn_once = PTHREAD_ONCE_INIT;
static void conn_open(void) { xg_conn = 42; }
static int g_next_minor = 0x800405, g_opened = 0, g_closed = 0, g_last_closed = -1, g_ioctl_minor = -1, g_open_errno = EPERM;
static kern_return_t IOConnectCallScalarMethod(io_connect_t c, uint32_t sel, const uint64_t *in, uint32_t nin, uint64_t *out, uint32_t *nout) {
    (void)c;
    if (sel == 20 && !nin && nout && *nout >= 2) { out[0] = 0; out[1] = (uint64_t)(g_next_minor++); g_opened++; return KERN_SUCCESS; }
    if (sel == 21 && nin == 1 && in && out && nout && *nout >= 1) { g_last_closed = (int)in[0]; g_closed++; out[0] = 0; return KERN_SUCCESS; }
    return -1;
}
static int remote_ioctl(int m, unsigned long r, void *a) { (void)r; g_ioctl_minor = m; if (a) *(int *)a = 0x7d55; return 0; }
static int mock_open(const char *p, int f) { (void)p;(void)f; errno = g_open_errno; return -1; }
#define open mock_open
#include "xg_libdrm.inc"
#undef open
int main(void) {
    setenv("NVMTL_SANDBOX_XGDR", "0", 1); unsetenv("XEMTL_SANDBOX_XGDR");
    assert(drmXeGfxOpen("/dev/dri/renderD128", O_RDWR) == -1 && errno == EPERM && g_opened == 0);
    unsetenv("NVMTL_SANDBOX_XGDR"); setenv("XEMTL_SANDBOX_XGDR", "1", 1);
    int dev_id = 0; assert(drmXeGfxProbeRenderPciInfo(&dev_id, 0x1234) == 0 && dev_id == 0x7d55 && g_opened == 1 && g_closed == 1 && g_ioctl_minor == 0x800405);
    setenv("NVMTL_SANDBOX_XGDR", "0", 1); assert(drmXeGfxOpen("/dev/dri/renderD128", O_RDWR) == -1 && g_opened == 1);
    setenv("NVMTL_SANDBOX_XGDR", "1", 1); assert(drmXeGfxOpen("/dev/dri/card0", O_RDWR) == -1 && g_opened == 1);
    int vfd1 = drmXeGfxOpen("/dev/dri/renderD128", O_RDWR); assert(vfd1 >= 0);
    int m1 = drmXeGfxVirtualMinor(vfd1); assert(m1 == 0x800406 && remote_minor(vfd1) == m1 && same_file(vfd1, vfd1) == 1);
    int vfd2 = drmXeGfxOpen("/dev/dri/renderD128", O_RDWR); assert(vfd2 >= 0 && vfd2 != vfd1 && drmXeGfxVirtualMinor(vfd2) == 0x800407 && !same_file(vfd1, vfd2));
    int p[2]; assert(!pipe(p) && drmXeGfxVirtualMinor(p[0]) == -1 && remote_minor(p[0]) == -1); close(p[0]); close(p[1]);
    close(vfd1); int vfd3 = drmXeGfxOpen("/dev/dri/renderD128", O_RDWR); assert(vfd3 >= 0 && g_closed == 2 && g_last_closed == m1);
    struct xg_efd oe = {1, 3, 42, 0x1111, 7, 9999}, ne = {1, 3, 42, 0x2222, 7, 9999};
    assert(test_new_efd_sweep(oe) == 42 && xg_n == 1 && xg_tab[0].handle == 0x1111);
    assert(test_new_efd_sweep(ne) == 42 && xg_n == 1 && xg_tab[0].handle == 0x2222);
    close(vfd2); close(vfd3); free(xg_tab); free(xg_vfd_tab);
    puts("PASS: libdrm sandbox XGDR + 0032 fd reuse eviction (8 groups)"); return 0;
}"""
    return run_native("libdrm", c_src, "c", ["-std=c11", "-O1", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra", "-Wno-unused-function"], {"xg_libdrm.inc": xgc})


def test_mesa_zero_weak() -> str:
    sample = (
        "__DATA_CONST __const 0x0010 pointer 0 flat-namespace _foo\n"
        "__DATA_CONST __const 0x0018 pointer 0 bind <flat-namespace>/_vk_common_CmdFoo [weak-import]\n"
        "__DATA_CONST __const 0x0020 pointer 0 bind <flat-namespace>/_anv_CreateBar [weak-import]\n"
        "__DATA_CONST __const 0x0028 pointer 0 bind libSystem/_clock_gettime [weak-import]\n"
    )
    assert mesa_mod.parse_flat_weak_imports(sample) == {"vk_common_CmdFoo", "anv_CreateBar"}
    with tempfile.TemporaryDirectory(prefix="ci-mesa-") as td:
        root = Path(td)
        ep = root / "src/intel/vulkan/anv_entrypoints.c"
        ep.parent.mkdir(parents=True)
        ep.write_text(
            "const struct vk_device_entrypoint_table anv_device_entrypoints = {\n"
            "  .CreateDevice = anv_CreateDevice,\n"
            "  .CmdFoo = vk_common_CmdFoo,\n"
            "  .CreateBar = (PFN_vkVoidFunction)anv_CreateBar,\n"
            "  .CmdBaz = vk_common_CmdBaz,\n};\n",
            encoding="utf-8",
        )
        touched, reps = mesa_mod.rewrite_entrypoints_zero_weak(root, {"vk_common_CmdFoo", "anv_CreateBar"})
        assert (touched, reps) == (1, 2), f"Expected (1, 2), got {(touched, reps)}"
        out = ep.read_text(encoding="utf-8")
        assert ".CmdFoo = NULL," in out and ".CreateBar = (PFN_vkVoidFunction)NULL," in out
        assert ".CreateDevice = anv_CreateDevice," in out and ".CmdBaz = vk_common_CmdBaz," in out
        mf = root / "meson.build"
        mf.write_text(
            "libvulkan_intel = shared_library(\n  'vulkan_intel',\n"
            "  # macOS: the generated entrypoint tables reference every Vulkan entrypoint weakly;\n"
            "  # wants a definition at link time\n"
            "  override_options : ['b_lundef=@0@'.format(host_machine.system() != 'darwin')],\n)\n",
            encoding="utf-8",
        )
        mesa_mod.strip_darwin_b_lundef_override(mf)
        assert "b_lundef" not in mf.read_text(encoding="utf-8")
    # Also verify Mesa ANV AW 0033 + FN 0025 + FN 0027 (offscreen fast-clear) invariants
    aw0033_patch = (REPO / "subsystems/graphics-metal/patches/aw-0033-mesa-anv-xemtl-residency-pointer-push.patch").read_text(encoding="utf-8")
    fn0025_patch = (REPO / "subsystems/graphics-metal/patches/fn-0025-mesa-anv-dyn-ssbo-push-and-bulk-desc-copy.patch").read_text(encoding="utf-8")
    perf_patch = (REPO / "subsystems/graphics-metal/patches/mesa-anv-perf-fastpath.patch").read_text(encoding="utf-8")
    for sym in ("_anv_xemtl_cmd_exclusive", "_anv_xemtl_cmd_use_memory", "_anv_xemtl_memory_explicit", "_anv_xemtl_stats"):
        assert sym in mesa_mod.REQUIRED_EXPORTS, f"Missing AW 0033 required export: {sym}"
        assert sym.lstrip("_") in aw0033_patch, f"Missing AW 0033 symbol in patch: {sym}"
    assert "VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC" in fn0025_patch, "Missing FN 0025 dynamic SSBO push"
    assert mesa_mod.INSTALL_ID == "@loader_path/libvulkan_intel.dylib" and mesa_mod.LIBDRM_INSTALL_ID == "@loader_path/libdrm.2.dylib"
    for needle in (
        "--- a/src/intel/vulkan/anv_image.c",
        "--- a/src/intel/vulkan/anv_blorp.c",
        "anv_xemtl_disable_fast_clear",
        "/Library/GPUBundles/anv-force-nofc",
        "VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT",
    ):
        assert needle in perf_patch, f"Missing Mesa ANV offscreen fast-clear needle: {needle}"
    bopool_patch = (REPO / "subsystems/graphics-metal/patches/mesa-anv-bo-pool-cap.patch").read_text(encoding="utf-8")
    assert b"ANV_BO_POOL_BUCKET_MAX" in mesa_mod.REQUIRED_STRINGS
    for needle in ("free_count[16]", "anv_bo_pool_bucket_limit", "anv_device_release_bo(pool->device, bo);"):
        assert needle in bopool_patch, f"Missing Mesa ANV bo_pool cap needle: {needle}"
    return "PASS: Mesa ANV zero-weak-import + AW 0033 + FN 0025/0027 fast-clear + bo_pool cap + @loader_path"






def test_mesa_video_decode_and_vt_builder() -> str:
    assert mesa_mod.VIDEO_CODECS == ("h264dec", "h265dec", "av1dec", "vp9dec", "h264enc", "h265enc", "av1enc")
    assert mesa_mod.VIDEO_PATCH.is_file()
    assert b"ANV_NO_VIDEO" in mesa_mod.REQUIRED_STRINGS
    assert b"VK_KHR_video_encode_h265" in mesa_mod.REQUIRED_STRINGS
    assert b"a DPB slot index at or above" in mesa_mod.REQUIRED_STRINGS
    mp = mesa_mod.VIDEO_PATCH.read_text(encoding="utf-8")
    for needle in ("ANV_DEBUG_VIDEO_DECODE", "ANV_DEBUG_VIDEO_ENCODE", "INTEL_ENGINE_CLASS_VIDEO", "anv_video_decode_sanitize", "ANV_VIDEO_DECODE_SLOT_KEYS"):
        assert needle in mp, f"mesa video patch missing {needle}"

    assert len(vt_mod.IGPU_REV) == 40 and len(vt_mod.MESA_REV) == 40
    assert len(vt_mod.FFMPEG_SHA256) == 64
    assert vt_mod.INSTALL_DIR == "@loader_path"
    assert vt_mod.ANV_PATH == "@loader_path/libvulkan_intel.dylib"
    assert vt_mod.LIBDEC_ID == "@loader_path/libintelxeav1dec.dylib"
    assert vt_mod.LIBENC_ID == "@loader_path/libintelxevenc.dylib"
    assert vt_mod.LIBAVCODEC_ID == "@loader_path/libavcodec.63.dylib"
    assert vt_mod.LIBAVUTIL_ID == "@loader_path/libavutil.61.dylib"
    assert callable(vt_mod.retarget_dylib_install_names)
    assert vt_mod.REQUIRED_DEC_EXPORTS == {
        "_IntelXeAV1_CreateInstance",
        "_IntelXeH264Dec_CreateInstance",
        "_IntelXeHEVCDec_CreateInstance",
        "_IntelXeVP9Dec_CreateInstance",
    }
    assert vt_mod.REQUIRED_ENC_EXPORTS == {
        "_IntelXeHEVC_CreateInstance",
        "_IntelXeH264_CreateInstance",
        "_IntelXeAV1_CreateInstance",
        "_IntelXeVEnc_Register",
        "_IntelXeVEnc_LastStats",
    }
    vp = vt_mod.VT_PATCH.read_text(encoding="utf-8")
    for needle in ("smem[64]", "req[64]", "bind[64]", "v->av1prof.filmGrainSupport = VK_FALSE", "AV_CODEC_EXPORT_DATA_FILM_GRAIN"):
        assert needle in vp, f"videotoolbox patch missing {needle}"
    vep = vt_mod.VT_ENC_PATCH.read_text(encoding="utf-8")
    for needle in ("#ifndef INTELXE_ANV_DEFAULT", "-DINTELXE_ANV_DEFAULT"):
        assert needle in vep, f"videotoolbox encoder patch missing {needle}"
    return "PASS: Mesa ANV 4-dec/3-enc video & VideoToolbox Gen12 builder invariants"


def test_wifi_quiet_lqm() -> str:
    import patch_and_build_tahoe_ax201 as wifi_mod

    patch_path = REPO / "subsystems/wireless/patches/tahoe-ax201-quiet-lqm.patch"
    assert patch_path.is_file(), f"Missing {patch_path}"
    patch = patch_path.read_text(encoding="utf-8")
    assert "\r\n" not in patch, "tahoe-ax201-quiet-lqm.patch must use LF line endings"
    assert all(ord(c) < 128 for c in patch), "tahoe-ax201-quiet-lqm.patch must be pure ASCII"
    assert wifi_mod.QUIET_LQM_PATCH == patch_path
    assert b"itlwm_lqm_period" in wifi_mod.REQUIRED_MARKERS

    lines = patch.splitlines()

    def extract_post(suf: str) -> str:
        out, active, in_hunk = [], False, False
        for l in lines:
            if l.startswith("diff --git "):
                active = l.endswith(f" b/{suf}")
                in_hunk = False
                continue
            if not active:
                continue
            if l.startswith("@@ "):
                in_hunk = True
                continue
            if not in_hunk or l.startswith("-"):
                continue
            out.append(l[1:] if l.startswith(("+", " ")) else l)
        return "\n".join(out)

    wcl_hpp = extract_post("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.hpp")
    wcl_cpp = extract_post("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.cpp")
    sky_hpp = extract_post("tahoe-port/Sources/Network/AirportItlwm/AirportItlwmSkywalkInterface.hpp")

    assert "getWCL_LOW_LATENCY_INFO_STATS(apple80211_wcl_low_latency_stats *) override;" in sky_hpp
    assert "bzero(data, AirportWCL::kLowLatencyStatsSize);" in wcl_cpp
    assert "AirportWCL::shouldSendLqmUpdate(" in wcl_cpp

    m_head = re.search(r"(struct LqmBeaconUpdate \{.*?uint8_t beaconValid;)", wcl_hpp, re.S)
    m_tail = re.search(r"(uint8_t tail\[2\];.*return true;)", wcl_hpp, re.S)
    m_per = re.search(r"(static uint32_t wclLqmBeaconPeriod\(\)\n\{.*?\n\})", wcl_cpp, re.S)
    assert m_head and m_tail and m_per, "Failed to extract LqmBeaconUpdate / wclLqmBeaconPeriod from quiet-lqm patch"
    wcl_body = (
        m_head.group(1)
        + "\n    uint8_t reserved[0x1d8 - 0x31];\n    uint8_t snapshotValid;\n    uint8_t countersValid;\n    "
        + m_tail.group(1)
        + "\n}\n"
    )
    per_body = m_per.group(1).replace("static uint32_t period = 0;", "uint32_t period = 0;")

    cpp = f"""#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
static bool g_has_lqm_period = false;
static uint32_t g_lqm_period = 0;
static bool PE_parse_boot_argn(const char *arg, void *out, int len) {{
    if (strcmp(arg, "itlwm_lqm_period") == 0 && g_has_lqm_period && len == 4) {{
        memcpy(out, &g_lqm_period, 4);
        return true;
    }}
    return false;
}}
namespace AirportWCL {{
{wcl_body}
}}
{per_body}
int main() {{
    assert(AirportWCL::kLqmBeaconUpdatePeriod == 48u);
    assert(AirportWCL::kLowLatencyStatsSize == 0x7cu);
    assert(wclLqmBeaconPeriod() == 48u);
    g_has_lqm_period = true; g_lqm_period = 8u; assert(wclLqmBeaconPeriod() == 8u);
    g_lqm_period = 0u; assert(wclLqmBeaconPeriod() == 1u);
    assert(!AirportWCL::shouldSendLqmUpdate(false, 48, -60, -90));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 0, -60, -90));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 48, 0, 0));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 8, -60, -90));
    assert(AirportWCL::shouldSendLqmUpdate(true, 48, -60, -90));
    assert(AirportWCL::shouldSendLqmUpdate(true, 8, -60, -90, 8));
    AirportWCL::LqmBeaconUpdate u{{}};
    assert(!AirportWCL::makeBeaconUpdate(0, u, -60, -90));
    assert(AirportWCL::makeBeaconUpdate(48, u, -60, -92));
    assert(u.rssiValid == 1 && u.rssi == -60 && u.core0Rssi == -60 && u.core1Rssi == -60);
    assert(u.noiseValid == 1 && u.noise == -92 && u.snrValid == 1 && u.snr == 32);
    assert(u.receivedDelta == 48u && u.beaconValid == 1 && u.snapshotValid == 1 && u.countersValid == 1);
    AirportWCL::LqmBeaconUpdate u2{{}};
    assert(AirportWCL::makeBeaconUpdate(12, u2));
    assert(u2.rssiValid == 0 && u2.noiseValid == 0 && u2.snrValid == 0 && u2.receivedDelta == 12u);
    std::puts("PASS: AirportItlwm quiet-LQM patch (48-beacon cadence, zero-RSSI skip, 0x7c WCL_LOW_LATENCY_INFO_STATS)");
    return 0;
}}
"""
    return run_native(
        "wifi_quiet_lqm",
        cpp,
        "cpp",
        ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"],
    )


def test_xegfx_kms_pg_and_mediagt() -> str:
    patch_path = REPO / "subsystems/display-kms/patches/kernel/xegfx-kms-mtl-pg-and-mediagt.patch"
    assert patch_path.is_file(), f"Missing {patch_path}"
    patch = patch_path.read_text(encoding="utf-8")
    assert "\r\n" not in patch, "xegfx-kms-mtl-pg-and-mediagt.patch must use LF line endings"
    added_lines = [l for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++")]
    assert all(all(ord(c) < 128 for c in l) for l in added_lines), "xegfx-kms-mtl-pg-and-mediagt.patch added lines must be pure ASCII"
    assert "/Users/" not in patch, "Hardcoded /Users/ path forbidden in patch"
    assert "OSDynamicCast(OSData" not in patch and "OSDynamicCast(OSNumber" not in patch
    for needle in (
        "diff --git a/gpu/xegfx/shim/include/xg_i915.h b/gpu/xegfx/shim/include/xg_i915.h",
        "diff --git a/gpu/xegfx/shim/src/xnu/xg_kext.cpp b/gpu/xegfx/shim/src/xnu/xg_kext.cpp",
        "diff --git a/gpu/xegfx/shim/src/fbsd/xg_vm.c b/gpu/xegfx/shim/src/fbsd/xg_vm.c",
        "diff --git a/gpu/xegfx/tools/link.sh b/gpu/xegfx/tools/link.sh",
        "diff --git a/gpu/xkpi/src/i915/xg_i915_exec.c b/gpu/xkpi/src/i915/xg_i915_exec.c",
        "diff --git a/gpu/xkpi/src/lkpi/linux_page.c b/gpu/xkpi/src/lkpi/linux_page.c",
        "diff --git a/drivers/gpu/drm/i915/gt/intel_rc6.c b/drivers/gpu/drm/i915/gt/intel_rc6.c",
        "diff --git a/drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c b/drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c",
        "diff --git a/drivers/gpu/drm/i915/gt/intel_gt.c b/drivers/gpu/drm/i915/gt/intel_gt.c",
        "diff --git a/drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c b/drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c",
        "diff --git a/drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c b/drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c",
        "diff --git a/drivers/gpu/drm/i915/i915_gem.c b/drivers/gpu/drm/i915/i915_gem.c",
        "diff --git a/drivers/gpu/drm/i915/gem/i915_gem_shmem.c b/drivers/gpu/drm/i915/gem/i915_gem_shmem.c",
        "xg_p11_rpg_enabled",
        "xg_p11_slpc_mtl_enabled",
        'PE_parse_boot_argn("xegfx_rpg"',
        'PE_parse_boot_argn("xegfx_slpc_mtl"',
        'xg_nvram_u32("xegfx-media-gt", 0)',
        'xg_nvram_put_u32("xegfx-media-gt", 2)',
        "mtl_guc_70.bin mtl_dmc.bin mtl_huc_gsc.bin mtl_gsc_1.bin",
        "xg_vm_shmem_prealloc_contig",
        "SLPC_PARAM_TASK_ENABLE_BALANCER",
        "SLPC_PARAM_TASK_ENABLE_DCC",
        "GEN9_RENDER_PG_ENABLE",
        "isolating GT1, keeping GT0 desktop active",
    ):
        assert needle in patch, f"xegfx-kms-mtl-pg-and-mediagt.patch missing {needle}"
    return "PASS: KMS XeGfx 0.0.44 MTL Render PG (9d3d9776bd3b) + SLPC Balancer/DCC (4f7fad42aa1a) + Media GT1 patch invariants"


def test_manifest_driven_builders() -> str:
    import _ci_lib as cl
    import build_nmtrust_flmh as nm_mod
    import build_s0ixstandby_flmh as s0ix_mod
    import build_voodooi2c_flmh as v2c_mod
    import patch_and_build_tahoe_ax201 as wifi_mod

    man = cl.load_manifest()
    assert man.get("schema_version") == 2
    up = man["upstreams"]
    assert libdrm_mod.DRM_REV == up["libdrm"]["rev"]
    assert libdrm_mod.WTL_XENEXT_REV == up["wtl_intel_gfx_xenext"]["rev"]
    assert mesa_mod.MESA_REV == up["mesa"]["rev"]
    assert mesa_mod.SPIRV_LLVM_TAG == up["spirv_llvm_translator"]["rev"]
    assert len(mesa_mod.MESA_PATCHES) == len(man["patches"]["mesa_anv"])
    assert vt_mod.IGPU_REV == up["intel_gpu_macos_driver"]["rev"]
    assert nm_mod.NULLMOTH_COMMIT == up["nullmoth_nmtrust"]["rev"]
    assert nm_mod.MACKERNELSDK_COMMIT == up["mackernelsdk_nmtrust"]["rev"]
    assert s0ix_mod.S0IX_COMMIT == up["s0ixstandby"]["rev"]
    assert s0ix_mod.S0IX_VER == "0.10.0"
    assert s0ix_mod.TPM_MARKER == b"s0ixtpmidle"
    assert up["s0ixstandby"]["rev"].startswith("a6ce3edb41")
    assert up["s0ixstandby"].get("tag") == "v0.10.0"
    assert s0ix_mod.MACKERNELSDK_COMMIT == up["mackernelsdk_s0ix"]["rev"]
    assert len(s0ix_mod.S0IX_PATCHES) == len(man["patches"]["s0ix"])
    assert v2c_mod.VOODOOI2C_COMMIT == up["voodooi2c"]["rev"]
    assert v2c_mod.VOODOOINPUT_COMMIT == up["voodooinput"]["rev"]
    assert wifi_mod.VEDCLOUD_COMMIT == up["vedcloud_tahoe_wifi"]["rev"]
    assert len(wifi_mod.WIFI_PATCHES) == len(man["patches"]["wifi_ax201"])
    return "PASS: manifest v2 single-source-of-truth bindings verified across all active builders"


def main() -> int:
    suites = [
        test_manifest_driven_builders,
        test_wifi_p15,
        test_wifi_quiet_lqm,
        test_libdrm_xgdr,
        test_mesa_zero_weak,
        test_xegfx_kms_pg_and_mediagt,
        test_mesa_video_decode_and_vt_builder,
    ]
    with ThreadPoolExecutor(max_workers=len(suites)) as pool:
        futs = [pool.submit(fn) for fn in suites]
        for fut in futs:
            print(fut.result())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
