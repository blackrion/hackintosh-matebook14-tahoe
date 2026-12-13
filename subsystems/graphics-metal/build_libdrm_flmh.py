#!/usr/bin/env python3
"""
Build libdrm.2.dylib (flmh-xgdr) for HUAWEI MateBook 14 2024 (FLMH-XX-PCB, 8086:7D55, macOS 26 Tahoe).

Applies WTLIntelGfx Darwin + XeGfx patches plus Fromnowon 0014 (sandbox virtual renderD fd via
IOAccelXeGfxDRMClient 'XGDR' sel=20/21, gated behind NVMTL_SANDBOX_XGDR / XEMTL_SANDBOX_XGDR or
/Library/GPUBundles/{nvmtl,xemtl}/enable-sandbox-xgdr) and ArrowWhatever 0032 (evict stale pipe
fd entries in new_efd() when XNU reuses a closed pipe's fd and VM_KERNEL_ADDRHASH inode).
"""
from pathlib import Path
import hashlib
import shutil
import sys

_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _ci_lib import (
    build_libdrm_meson,
    codesign_bundle,
    find_sdk,
    git_shallow_clone,
    manifest_upstream,
    nm_undef_symbols,
    run,
    toolchain_info,
    verify_macho_dylib,
    write_report,
    write_x86_64_cross_ini,
    zip_and_sha256,
)

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "build_libdrm"
DRM_DIR = WORK / "drm"
WTL_DIR = WORK / "WTLIntelGfx"
PREFIX = WORK / "prefix"
DIST = ROOT / "dist"

DRM_REPO, DRM_REV = manifest_upstream("libdrm")
WTL_REPO, WTL_XENEXT_REV = manifest_upstream("wtl_intel_gfx_xenext")
INSTALL_ID = "@loader_path/libdrm.2.dylib"

# Standalone required libdrm ABI exports (decoupled from legacy baseline_xegfxaccel_symbols.json).
LIBDRM_REQUIRED_EXPORTS = frozenset({
    "_drmAuthMagic",
    "_drmCrtcGetSequence",
    "_drmCrtcQueueSequence",
    "_drmDevicesEqual",
    "_drmDropMaster",
    "_drmFreeDevice",
    "_drmFreeDevices",
    "_drmFreeVersion",
    "_drmGetCap",
    "_drmGetDevice2",
    "_drmGetDevices2",
    "_drmGetVersion",
    "_drmHandleEvent",
    "_drmIoctl",
    "_drmIsMaster",
    "_drmModeAddFB2WithModifiers",
    "_drmModeAtomicAddProperty",
    "_drmModeAtomicAlloc",
    "_drmModeAtomicCommit",
    "_drmModeAtomicFree",
    "_drmModeConnectorSetProperty",
    "_drmModeCreatePropertyBlob",
    "_drmModeFreeConnector",
    "_drmModeFreeCrtc",
    "_drmModeFreeEncoder",
    "_drmModeFreeObjectProperties",
    "_drmModeFreePlane",
    "_drmModeFreePlaneResources",
    "_drmModeFreeProperty",
    "_drmModeFreePropertyBlob",
    "_drmModeFreeResources",
    "_drmModeGetConnector",
    "_drmModeGetConnectorCurrent",
    "_drmModeGetCrtc",
    "_drmModeGetEncoder",
    "_drmModeGetPlane",
    "_drmModeGetPlaneResources",
    "_drmModeGetProperty",
    "_drmModeGetPropertyBlob",
    "_drmModeGetResources",
    "_drmModeObjectGetProperties",
    "_drmModeRmFB",
    "_drmNmxMmap",
    "_drmNmxMunmap",
    "_drmPrimeFDToHandle",
    "_drmSetClientCap",
    "_drmSetMaster",
    "_drmSyncobjCreate",
    "_drmSyncobjDestroy",
    "_drmSyncobjExportSyncFile",
    "_drmSyncobjFDToHandle",
    "_drmSyncobjHandleToFD",
    "_drmSyncobjImportSyncFile",
    "_drmSyncobjQuery2",
    "_drmSyncobjReset",
    "_drmSyncobjSignal",
    "_drmSyncobjTimelineSignal",
    "_drmSyncobjTimelineWait",
    "_drmSyncobjTransfer",
    "_drmSyncobjWait",
    "_drmXeGfxOpen",
})

REQUIRED_NEW_EXPORTS = {
    "_drmXeGfxVirtualMinor",
    "_drmXeGfxProbeRenderPciInfo",
}

REQUIRED_STRINGS = [
    b"NVMTL_SANDBOX_XGDR",
    b"XEMTL_SANDBOX_XGDR",
    b"/Library/GPUBundles/nvmtl/enable-sandbox-xgdr",
    b"/Library/GPUBundles/xemtl/enable-sandbox-xgdr",
    b"/dev/dri/renderD128",
]


def patch_sandbox_xgdr_libdrm(drm_dir: Path):
    """Port Fromnowon 0014 onto WTLIntelGfx-patched libdrm (xf86drm.c, xf86drm_xegfx.c, xf86drm_xegfx.h)."""
    hdr = drm_dir / "xf86drm_xegfx.h"
    htxt = hdr.read_text(encoding="utf-8")
    old_h = "int drmXeGfxOpen(const char *path, int flags);\n"
    new_h = (
        old_h
        + "int drmXeGfxVirtualMinor(int fd);\n"
        + "int drmXeGfxProbeRenderPciInfo(void *pinfo_out, unsigned long ioctl_cmd);\n"
    )
    assert old_h in htxt, f"Expected drmXeGfxOpen prototype not found in {hdr}"
    hdr.write_text(htxt.replace(old_h, new_h, 1), encoding="utf-8")

    xgc = drm_dir / "xf86drm_xegfx.c"
    ctxt = xgc.read_text(encoding="utf-8")
    old_inc = "#include <stdint.h>\n#include <stdlib.h>\n"
    new_inc = "#include <stdatomic.h>\n#include <stdint.h>\n#include <stdlib.h>\n#include <string.h>\n"
    assert old_inc in ctxt, f"Expected includes not found in {xgc}"
    ctxt = ctxt.replace(old_inc, new_inc, 1)

    old_remote = (
        "static int remote_minor(int fd)\n"
        "{\n"
        "    struct stat st;\n"
        "    int fl = fcntl(fd, F_GETFL);\n"
        "\n"
        "    if (fl == -1 || (fl & O_ACCMODE) != O_RDONLY || fstat(fd, &st) != 0 || !S_ISCHR(st.st_mode))\n"
        "        return -1;\n"
        "    if ((st.st_rdev & XG_FD_INST_FLAG) == 0)\n"
        "        return -1;\n"
        "    return (int)(st.st_rdev & 0xffffff);\n"
        "}\n"
    )
    new_remote = (
        "struct xg_vfd {\n"
        "    int fd;\n"
        "    dev_t dev;\n"
        "    ino_t ino;\n"
        "    int minor;\n"
        "};\n"
        "static struct xg_vfd *xg_vfd_tab;\n"
        "static int xg_vfd_n, xg_vfd_cap;\n"
        "static _Atomic int xg_vfd_active;\n"
        "static pthread_mutex_t xg_vfd_lock = PTHREAD_MUTEX_INITIALIZER;\n"
        "\n"
        "/*\n"
        " * Lock-free fd -> remote minor fast cache to eliminate per-ioctl fstat(2)/fcntl(2)\n"
        " * and xg_vfd_lock contention on hot DRM submission loops.\n"
        " * Slot values: XG_RCACHE_UNSET (-2), XG_RCACHE_LOCAL (-1, RW char node), >=0 (remote minor).\n"
        " */\n"
        "#define XG_RCACHE_MAX 1024\n"
        "#define XG_RCACHE_UNSET (-2)\n"
        "#define XG_RCACHE_LOCAL (-1)\n"
        "static _Atomic int xg_rcache[XG_RCACHE_MAX];\n"
        "static pthread_once_t xg_rcache_once = PTHREAD_ONCE_INIT;\n"
        "\n"
        "static void xg_rcache_reset_all(void)\n"
        "{\n"
        "    int i;\n"
        "    for (i = 0; i < XG_RCACHE_MAX; i++)\n"
        "        atomic_store_explicit(&xg_rcache[i], XG_RCACHE_UNSET, memory_order_relaxed);\n"
        "}\n"
        "\n"
        "static void xg_rcache_init(void)\n"
        "{\n"
        "    xg_rcache_reset_all();\n"
        "    pthread_atfork(NULL, NULL, xg_rcache_reset_all);\n"
        "}\n"
        "\n"
        "static inline void xg_rcache_set(int fd, int val)\n"
        "{\n"
        "    pthread_once(&xg_rcache_once, xg_rcache_init);\n"
        "    if ((unsigned)fd < XG_RCACHE_MAX)\n"
        "        atomic_store_explicit(&xg_rcache[fd], val, memory_order_release);\n"
        "}\n"
        "\n"
        "static inline void xg_rcache_invalidate(int fd)\n"
        "{\n"
        "    if ((unsigned)fd < XG_RCACHE_MAX)\n"
        "        atomic_store_explicit(&xg_rcache[fd], XG_RCACHE_UNSET, memory_order_release);\n"
        "}\n"
        "\n"
        "static int xg_sandbox_xgdr_enabled(void)\n"
        "{\n"
        "    const char *env = getenv(\"NVMTL_SANDBOX_XGDR\");\n"
        "    if (env != NULL)\n"
        "        return env[0] == '1';\n"
        "    env = getenv(\"XEMTL_SANDBOX_XGDR\");\n"
        "    if (env != NULL)\n"
        "        return env[0] == '1';\n"
        "    return access(\"/Library/GPUBundles/nvmtl/enable-sandbox-xgdr\", F_OK) == 0 ||\n"
        "           access(\"/Library/GPUBundles/xemtl/enable-sandbox-xgdr\", F_OK) == 0;\n"
        "}\n"
        "\n"
        "static int xg_vfd_alive(const struct xg_vfd *v)\n"
        "{\n"
        "    struct stat st;\n"
        "    return fstat(v->fd, &st) == 0 && S_ISFIFO(st.st_mode) && st.st_dev == v->dev && st.st_ino == v->ino;\n"
        "}\n"
        "\n"
        "static int xg_remote_open_minor(void)\n"
        "{\n"
        "    uint64_t out[2] = { EIO, ~0ULL };\n"
        "    uint32_t n = 2;\n"
        "    kern_return_t kr;\n"
        "\n"
        "    if (!xg_sandbox_xgdr_enabled()) {\n"
        "        errno = EPERM;\n"
        "        return -1;\n"
        "    }\n"
        "    pthread_once(&xg_conn_once, conn_open);\n"
        "    if (!xg_conn) {\n"
        "        errno = EPERM;\n"
        "        return -1;\n"
        "    }\n"
        "    kr = IOConnectCallScalarMethod(xg_conn, 20, NULL, 0, out, &n);\n"
        "    if (kr != KERN_SUCCESS) {\n"
        "        errno = EIO;\n"
        "        return -1;\n"
        "    }\n"
        "    if (out[0] != 0 || out[1] == ~0ULL) {\n"
        "        errno = (int)(out[0] ? out[0] : EIO);\n"
        "        return -1;\n"
        "    }\n"
        "    return (int)out[1];\n"
        "}\n"
        "\n"
        "static void xg_remote_close_minor(int minor)\n"
        "{\n"
        "    uint64_t in = (uint64_t)(unsigned int)minor, out = 0;\n"
        "    uint32_t n = 1;\n"
        "\n"
        "    if (minor < 0 || !xg_conn)\n"
        "        return;\n"
        "    (void)IOConnectCallScalarMethod(xg_conn, 21, &in, 1, &out, &n);\n"
        "}\n"
        "\n"
        "static int xg_vfd_lookup_stat(int fd, const struct stat *st)\n"
        "{\n"
        "    int i, minor = -1, stale_minor = -1;\n"
        "\n"
        "    if (fd < 0 || atomic_load_explicit(&xg_vfd_active, memory_order_relaxed) == 0)\n"
        "        return -1;\n"
        "    if (!S_ISFIFO(st->st_mode))\n"
        "        return -1;\n"
        "    pthread_mutex_lock(&xg_vfd_lock);\n"
        "    for (i = 0; i < xg_vfd_n; i++) {\n"
        "        if (xg_vfd_tab[i].fd == fd) {\n"
        "            if (xg_vfd_tab[i].dev == st->st_dev && xg_vfd_tab[i].ino == st->st_ino) {\n"
        "                minor = xg_vfd_tab[i].minor;\n"
        "            } else {\n"
        "                stale_minor = xg_vfd_tab[i].minor;\n"
        "                xg_vfd_tab[i] = xg_vfd_tab[--xg_vfd_n];\n"
        "                atomic_store_explicit(&xg_vfd_active, xg_vfd_n > 0 ? 1 : 0, memory_order_relaxed);\n"
        "                xg_rcache_invalidate(fd);\n"
        "            }\n"
        "            break;\n"
        "        }\n"
        "    }\n"
        "    pthread_mutex_unlock(&xg_vfd_lock);\n"
        "    if (stale_minor >= 0)\n"
        "        xg_remote_close_minor(stale_minor);\n"
        "    return minor;\n"
        "}\n"
        "\n"
        "drm_public int drmXeGfxVirtualMinor(int fd)\n"
        "{\n"
        "    struct stat st;\n"
        "\n"
        "    if (fd < 0 || atomic_load_explicit(&xg_vfd_active, memory_order_relaxed) == 0)\n"
        "        return -1;\n"
        "    if (fstat(fd, &st) != 0 || !S_ISFIFO(st.st_mode))\n"
        "        return -1;\n"
        "    return xg_vfd_lookup_stat(fd, &st);\n"
        "}\n"
        "\n"
        "static int remote_minor_slow(int fd)\n"
        "{\n"
        "    struct stat st;\n"
        "    int fl, m;\n"
        "\n"
        "    if (fd < 0 || fstat(fd, &st) != 0)\n"
        "        return -1;\n"
        "    if (S_ISFIFO(st.st_mode)) {\n"
        "        m = xg_vfd_lookup_stat(fd, &st);\n"
        "        if (m >= 0)\n"
        "            xg_rcache_set(fd, m);\n"
        "        return m;\n"
        "    }\n"
        "    if (!S_ISCHR(st.st_mode))\n"
        "        return -1;\n"
        "    if ((st.st_rdev & XG_FD_INST_FLAG) == 0)\n"
        "        return -1;\n"
        "    fl = fcntl(fd, F_GETFL);\n"
        "    if (fl == -1)\n"
        "        return -1;\n"
        "    if ((fl & O_ACCMODE) != O_RDONLY) {\n"
        "        xg_rcache_set(fd, XG_RCACHE_LOCAL);\n"
        "        return -1;\n"
        "    }\n"
        "    m = (int)(st.st_rdev & 0xffffff);\n"
        "    xg_rcache_set(fd, m);\n"
        "    return m;\n"
        "}\n"
        "\n"
        "static int remote_minor(int fd)\n"
        "{\n"
        "    pthread_once(&xg_rcache_once, xg_rcache_init);\n"
        "    if ((unsigned)fd < XG_RCACHE_MAX) {\n"
        "        int c = atomic_load_explicit(&xg_rcache[fd], memory_order_acquire);\n"
        "        if (c != XG_RCACHE_UNSET)\n"
        "            return c;\n"
        "    }\n"
        "    return remote_minor_slow(fd);\n"
        "}\n"
    )
    assert old_remote in ctxt, f"Expected remote_minor not found in {xgc}"
    ctxt = ctxt.replace(old_remote, new_remote, 1)

    old_open = (
        "/* open(2), falling back to read-only where a sandbox refuses write access (WindowServer) */\n"
        "drm_public int drmXeGfxOpen(const char *path, int flags)\n"
        "{\n"
        "    int fd = open(path, flags);\n"
        "\n"
        "    if (fd < 0 && (errno == EPERM || errno == EACCES) && (flags & O_ACCMODE) == O_RDWR)\n"
        "        fd = open(path, (flags & ~O_ACCMODE) | O_RDONLY);\n"
        "    return fd;\n"
        "}\n"
    )
    new_open = (
        "drm_public int drmXeGfxProbeRenderPciInfo(void *pinfo_out, unsigned long ioctl_cmd)\n"
        "{\n"
        "    int minor = xg_remote_open_minor();\n"
        "    int r, saved;\n"
        "\n"
        "    if (minor < 0)\n"
        "        return -1;\n"
        "    r = remote_ioctl(minor, ioctl_cmd, pinfo_out);\n"
        "    saved = errno;\n"
        "    xg_remote_close_minor(minor);\n"
        "    errno = saved;\n"
        "    return r;\n"
        "}\n"
        "\n"
        "/* open(2), falling back to read-only (WindowServer) and then to an 'XGDR' virtual pipe fd (App Sandbox) */\n"
        "drm_public int drmXeGfxOpen(const char *path, int flags)\n"
        "{\n"
        "    int fd = open(path, flags);\n"
        "\n"
        "    if (fd < 0 && (errno == EPERM || errno == EACCES) && (flags & O_ACCMODE) == O_RDWR)\n"
        "        fd = open(path, (flags & ~O_ACCMODE) | O_RDONLY);\n"
        "    if (fd < 0 && (errno == EPERM || errno == EACCES) && path && strstr(path, \"renderD\") != NULL) {\n"
        "        int minor = xg_remote_open_minor();\n"
        "        int p[2], i;\n"
        "        struct stat st;\n"
        "\n"
        "        if (minor < 0)\n"
        "            return -1;\n"
        "        if (pipe(p) != 0) {\n"
        "            int saved = errno;\n"
        "            xg_remote_close_minor(minor);\n"
        "            errno = saved;\n"
        "            return -1;\n"
        "        }\n"
        "        close(p[1]);\n"
        "        fcntl(p[0], F_SETFD, FD_CLOEXEC);\n"
        "        if (fstat(p[0], &st) != 0) {\n"
        "            int saved = errno;\n"
        "            close(p[0]);\n"
        "            xg_remote_close_minor(minor);\n"
        "            errno = saved;\n"
        "            return -1;\n"
        "        }\n"
        "        {\n"
        "            int stale[64], nstale = 0, j;\n"
        "            pthread_mutex_lock(&xg_vfd_lock);\n"
        "            for (i = xg_vfd_n - 1; i >= 0; i--) {\n"
        "                if (xg_vfd_tab[i].fd == p[0] || !xg_vfd_alive(&xg_vfd_tab[i])) {\n"
        "                    xg_rcache_invalidate(xg_vfd_tab[i].fd);\n"
        "                    if (nstale < 64)\n"
        "                        stale[nstale++] = xg_vfd_tab[i].minor;\n"
        "                    xg_vfd_tab[i] = xg_vfd_tab[--xg_vfd_n];\n"
        "                }\n"
        "            }\n"
        "            if (xg_vfd_n == xg_vfd_cap) {\n"
        "                int cap = xg_vfd_cap ? 2 * xg_vfd_cap : 16;\n"
        "                struct xg_vfd *t = realloc(xg_vfd_tab, cap * sizeof(*t));\n"
        "                if (!t) {\n"
        "                    atomic_store_explicit(&xg_vfd_active, xg_vfd_n > 0 ? 1 : 0, memory_order_relaxed);\n"
        "                    pthread_mutex_unlock(&xg_vfd_lock);\n"
        "                    for (j = 0; j < nstale; j++)\n"
        "                        xg_remote_close_minor(stale[j]);\n"
        "                    close(p[0]);\n"
        "                    xg_remote_close_minor(minor);\n"
        "                    errno = ENOMEM;\n"
        "                    return -1;\n"
        "                }\n"
        "                xg_vfd_tab = t;\n"
        "                xg_vfd_cap = cap;\n"
        "            }\n"
        "            xg_vfd_tab[xg_vfd_n++] = (struct xg_vfd){ .fd = p[0], .dev = st.st_dev, .ino = st.st_ino, .minor = minor };\n"
        "            atomic_store_explicit(&xg_vfd_active, 1, memory_order_relaxed);\n"
        "            xg_rcache_set(p[0], minor);\n"
        "            pthread_mutex_unlock(&xg_vfd_lock);\n"
        "            for (j = 0; j < nstale; j++)\n"
        "                xg_remote_close_minor(stale[j]);\n"
        "        }\n"
        "        return p[0];\n"
        "    }\n"
        "    if (fd >= 0)\n"
        "        xg_rcache_invalidate(fd);\n"
        "    return fd;\n"
        "}\n"
    )
    assert old_open in ctxt, f"Expected drmXeGfxOpen not found in {xgc}"
    ctxt = ctxt.replace(old_open, new_open, 1)

    old_same = (
        "static int same_file(int a, int b)\n"
        "{\n"
        "    struct stat sa, sb;\n"
        "\n"
        "    return a == b || (fstat(a, &sa) == 0 && fstat(b, &sb) == 0 && sa.st_rdev == sb.st_rdev);\n"
        "}\n"
    )
    new_same = (
        "static int same_file(int a, int b)\n"
        "{\n"
        "    struct stat sa, sb;\n"
        "    int ma, mb;\n"
        "\n"
        "    if (a == b)\n"
        "        return 1;\n"
        "    ma = drmXeGfxVirtualMinor(a);\n"
        "    mb = drmXeGfxVirtualMinor(b);\n"
        "    if (ma >= 0 || mb >= 0)\n"
        "        return ma >= 0 && ma == mb;\n"
        "    return fstat(a, &sa) == 0 && fstat(b, &sb) == 0 && sa.st_rdev == sb.st_rdev;\n"
        "}\n"
    )
    assert old_same in ctxt, f"Expected same_file not found in {xgc}"
    xgc.write_text(ctxt.replace(old_same, new_same, 1), encoding="utf-8")

    drm_c = drm_dir / "xf86drm.c"
    dtxt = drm_c.read_text(encoding="utf-8")
    old_d1 = (
        "drm_public int drmGetDevice2(int fd, uint32_t flags, drmDevicePtr *device)\n"
        "{\n"
        "    struct stat sbuf;\n"
        "\n"
        "    if (fd == -1)\n"
        "        return -EINVAL;\n"
    )
    new_d1 = (
        "#ifdef __APPLE__\n"
        "static int drmXeGfxBuildVirtualDevice(const struct drm_pciinfo *pinfo,\n"
        "                                      bool fetch_deviceinfo,\n"
        "                                      drmDevicePtr *device)\n"
        "{\n"
        "    drmDevicePtr dev;\n"
        "    char *addr;\n"
        "\n"
        "    dev = drmDeviceAlloc(DRM_NODE_RENDER, \"/dev/dri/renderD128\",\n"
        "                         sizeof(drmPciBusInfo), sizeof(drmPciDeviceInfo), &addr);\n"
        "    if (!dev)\n"
        "        return -ENOMEM;\n"
        "\n"
        "    dev->bustype = DRM_BUS_PCI;\n"
        "    dev->businfo.pci = (drmPciBusInfoPtr)addr;\n"
        "    dev->businfo.pci->domain = pinfo->domain;\n"
        "    dev->businfo.pci->bus = pinfo->bus;\n"
        "    dev->businfo.pci->dev = pinfo->dev;\n"
        "    dev->businfo.pci->func = pinfo->func;\n"
        "\n"
        "    if (fetch_deviceinfo) {\n"
        "        addr += sizeof(drmPciBusInfo);\n"
        "        dev->deviceinfo.pci = (drmPciDeviceInfoPtr)addr;\n"
        "        dev->deviceinfo.pci->vendor_id = pinfo->vendor_id;\n"
        "        dev->deviceinfo.pci->device_id = pinfo->device_id;\n"
        "        dev->deviceinfo.pci->subvendor_id = pinfo->subvendor_id;\n"
        "        dev->deviceinfo.pci->subdevice_id = pinfo->subdevice_id;\n"
        "        dev->deviceinfo.pci->revision_id = pinfo->revision_id;\n"
        "    }\n"
        "\n"
        "    *device = dev;\n"
        "    return 0;\n"
        "}\n"
        "#endif\n"
        "\n"
        + old_d1
        + "\n"
        + "#ifdef __APPLE__\n"
        + "    if (drmXeGfxVirtualMinor(fd) >= 0) {\n"
        + "        struct drm_pciinfo pinfo;\n"
        + "        if (drm_device_validate_flags(flags))\n"
        + "            return -EINVAL;\n"
        + "        memclear(pinfo);\n"
        + "        if (drmIoctl(fd, DRM_IOCTL_GET_PCIINFO, &pinfo) != 0)\n"
        + "            return -errno;\n"
        + "        return drmXeGfxBuildVirtualDevice(&pinfo, true, device);\n"
        + "    }\n"
        + "#endif\n"
    )
    assert old_d1 in dtxt, f"Expected drmGetDevice2 anchor not found in {drm_c}"
    dtxt = dtxt.replace(old_d1, new_d1, 1)

    old_d2 = (
        "    if (drm_device_validate_flags(flags))\n"
        "        return -EINVAL;\n"
        "\n"
        "    sysdir = opendir(DRM_DIR_NAME);\n"
        "    if (!sysdir)\n"
        "        return -errno;\n"
    )
    new_d2 = (
        "    if (drm_device_validate_flags(flags))\n"
        "        return -EINVAL;\n"
        "\n"
        "    sysdir = opendir(DRM_DIR_NAME);\n"
        "    if (!sysdir) {\n"
        "#ifdef __APPLE__\n"
        "        if (errno == EPERM || errno == EACCES) {\n"
        "            struct drm_pciinfo pinfo;\n"
        "            memclear(pinfo);\n"
        "            if (drmXeGfxProbeRenderPciInfo(&pinfo, DRM_IOCTL_GET_PCIINFO) == 0) {\n"
        "                if (devices == NULL)\n"
        "                    return 1;\n"
        "                if (max_devices <= 0)\n"
        "                    return 0;\n"
        "                ret = drmXeGfxBuildVirtualDevice(&pinfo, true, &devices[0]);\n"
        "                return ret ? ret : 1;\n"
        "            }\n"
        "        }\n"
        "#endif\n"
        "        return -errno;\n"
        "    }\n"
    )
    assert dtxt.count(old_d2) == 1, f"Expected unique drmGetDevices2 anchor in {drm_c}, got {dtxt.count(old_d2)}"
    dtxt = dtxt.replace(old_d2, new_d2, 1)

    old_d3 = (
        "drm_public char *drmGetDeviceNameFromFd2(int fd)\n"
        "{\n"
    )
    new_d3 = (
        "drm_public char *drmGetDeviceNameFromFd2(int fd)\n"
        "{\n"
        "#ifdef __APPLE__\n"
        "    if (drmXeGfxVirtualMinor(fd) >= 0)\n"
        "        return strdup(\"/dev/dri/renderD128\");\n"
        "#endif\n"
    )
    assert old_d3 in dtxt, f"Expected drmGetDeviceNameFromFd2 anchor not found in {drm_c}"
    drm_c.write_text(dtxt.replace(old_d3, new_d3, 1), encoding="utf-8")
    print("Applied Fromnowon 0014 sandbox XGDR virtual-fd hooks to libdrm.", flush=True)


def patch_stale_export_fd_libdrm(drm_dir: Path):
    """Port ArrowWhatever 0032: evict stale pipe-fd entries on reuse in new_efd()."""
    xgc = drm_dir / "xf86drm_xegfx.c"
    ctxt = xgc.read_text(encoding="utf-8")
    old = (
        "    /* stand-ins the caller has closed since: their numbers now name something else, or nothing */\n"
        "    for (i = xg_n - 1; i >= 0; i--)\n"
        "        if (!still_ours(&xg_tab[i]))\n"
        "            drop(i);\n"
    )
    new = (
        "    /*\n"
        "     * ArrowWhatever 0032: XNU assigns pipes VM_KERNEL_ADDRHASH(pipe), so closing and\n"
        "     * recreating a pipe can reuse both fd number and (dev, ino), leaving lookup() returning\n"
        "     * a stale GEM/syncobj handle. Always evict any entry with the newly returned fd.\n"
        "     */\n"
        "    for (i = xg_n - 1; i >= 0; i--)\n"
        "        if (xg_tab[i].fd == e.fd || !still_ours(&xg_tab[i]))\n"
        "            drop(i);\n"
    )
    assert old in ctxt, f"Expected new_efd() stale-entry sweep not found in {xgc}"
    xgc.write_text(ctxt.replace(old, new, 1), encoding="utf-8")
    print("Applied ArrowWhatever 0032 stale pipe-fd eviction in new_efd().", flush=True)


def patch_ioctl_fastpath_libdrm(drm_dir: Path):
    """Eliminate per-ioctl mutex on empty stand-in table, add EBADF cache self-heal and drmClose invalidation."""
    hdr = drm_dir / "xf86drm_xegfx.h"
    htxt = hdr.read_text(encoding="utf-8")
    old_h = "int drmXeGfxProbeRenderPciInfo(void *pinfo_out, unsigned long ioctl_cmd);\n"
    new_h = old_h + "void drmXeGfxInvalidateFd(int fd);\n"
    assert old_h in htxt, f"Expected prototype anchor not found in {hdr}"
    hdr.write_text(htxt.replace(old_h, new_h, 1), encoding="utf-8")

    xgc = drm_dir / "xf86drm_xegfx.c"
    ctxt = xgc.read_text(encoding="utf-8")

    old_lock = "static int xg_n, xg_cap;\nstatic pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;\n"
    new_lock = (
        "static int xg_n, xg_cap;\n"
        "static _Atomic int xg_n_atomic;\n"
        "static pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;\n"
    )
    assert old_lock in ctxt, f"Expected xg_lock anchor not found in {xgc}"
    ctxt = ctxt.replace(old_lock, new_lock, 1)

    old_raw = (
        "drm_public int drmXeGfxRawIoctl(int fd, unsigned long request, void *arg)\n"
        "{\n"
        "    int ret, minor = remote_minor(fd);\n"
        "\n"
        "    if (minor >= 0)\n"
        "        return remote_ioctl(minor, request, arg);\n"
        "    do {\n"
        "        ret = ioctl(fd, request, arg);\n"
        "    } while (ret == -1 && (errno == EINTR || errno == EAGAIN));\n"
        "    return ret;\n"
        "}\n"
    )
    new_raw = (
        "drm_private void drmXeGfxInvalidateFd(int fd)\n"
        "{\n"
        "    int i, stale_minor = -1;\n"
        "\n"
        "    xg_rcache_invalidate(fd);\n"
        "    if (fd < 0 || atomic_load_explicit(&xg_vfd_active, memory_order_relaxed) == 0)\n"
        "        return;\n"
        "    pthread_mutex_lock(&xg_vfd_lock);\n"
        "    for (i = 0; i < xg_vfd_n; i++) {\n"
        "        if (xg_vfd_tab[i].fd == fd) {\n"
        "            stale_minor = xg_vfd_tab[i].minor;\n"
        "            xg_vfd_tab[i] = xg_vfd_tab[--xg_vfd_n];\n"
        "            atomic_store_explicit(&xg_vfd_active, xg_vfd_n > 0 ? 1 : 0, memory_order_relaxed);\n"
        "            break;\n"
        "        }\n"
        "    }\n"
        "    pthread_mutex_unlock(&xg_vfd_lock);\n"
        "    if (stale_minor >= 0)\n"
        "        xg_remote_close_minor(stale_minor);\n"
        "}\n"
        "\n"
        "drm_public int drmXeGfxRawIoctl(int fd, unsigned long request, void *arg)\n"
        "{\n"
        "    int ret, cached = XG_RCACHE_UNSET, minor;\n"
        "\n"
        "    pthread_once(&xg_rcache_once, xg_rcache_init);\n"
        "    if ((unsigned)fd < XG_RCACHE_MAX)\n"
        "        cached = atomic_load_explicit(&xg_rcache[fd], memory_order_acquire);\n"
        "    minor = (cached != XG_RCACHE_UNSET) ? cached : remote_minor_slow(fd);\n"
        "    if (minor >= 0) {\n"
        "        ret = remote_ioctl(minor, request, arg);\n"
        "        if (ret == -1 && cached >= 0 && (errno == EBADF || errno == ENXIO || errno == ENODEV)) {\n"
        "            xg_rcache_invalidate(fd);\n"
        "            minor = remote_minor_slow(fd);\n"
        "            if (minor >= 0 && minor != cached)\n"
        "                return remote_ioctl(minor, request, arg);\n"
        "            if (minor < 0)\n"
        "                goto local_ioctl;\n"
        "        }\n"
        "        return ret;\n"
        "    }\n"
        "local_ioctl:\n"
        "    do {\n"
        "        ret = ioctl(fd, request, arg);\n"
        "    } while (ret == -1 && (errno == EINTR || errno == EAGAIN));\n"
        "    if (ret == -1 && cached == XG_RCACHE_LOCAL && (errno == EBADF || errno == ENOTTY || errno == EPERM)) {\n"
        "        xg_rcache_invalidate(fd);\n"
        "        minor = remote_minor_slow(fd);\n"
        "        if (minor >= 0)\n"
        "            return remote_ioctl(minor, request, arg);\n"
        "    }\n"
        "    return ret;\n"
        "}\n"
    )
    assert old_raw in ctxt, f"Expected drmXeGfxRawIoctl anchor not found in {xgc}"
    ctxt = ctxt.replace(old_raw, new_raw, 1)

    old_drop = "    xg_tab[i] = xg_tab[--xg_n];\n}"
    new_drop = "    xg_tab[i] = xg_tab[--xg_n];\n    atomic_store_explicit(&xg_n_atomic, xg_n, memory_order_release);\n}"
    assert old_drop in ctxt, f"Expected drop() anchor not found in {xgc}"
    ctxt = ctxt.replace(old_drop, new_drop, 1)

    old_ins = "    xg_tab[xg_n++] = e;\n    pthread_mutex_unlock(&xg_lock);"
    new_ins = (
        "    xg_tab[xg_n++] = e;\n"
        "    atomic_store_explicit(&xg_n_atomic, xg_n, memory_order_release);\n"
        "    pthread_mutex_unlock(&xg_lock);"
    )
    assert old_ins in ctxt, f"Expected new_efd() insert anchor not found in {xgc}"
    ctxt = ctxt.replace(old_ins, new_ins, 1)

    old_lkp = (
        "static int lookup(int fd, struct xg_efd *out)\n"
        "{\n"
        "    int i, found = 0;\n"
        "\n"
        "    pthread_mutex_lock(&xg_lock);\n"
    )
    new_lkp = (
        "static int lookup(int fd, struct xg_efd *out)\n"
        "{\n"
        "    int i, found = 0;\n"
        "\n"
        "    if (atomic_load_explicit(&xg_n_atomic, memory_order_acquire) == 0)\n"
        "        return 0;\n"
        "    pthread_mutex_lock(&xg_lock);\n"
    )
    assert old_lkp in ctxt, f"Expected lookup() anchor not found in {xgc}"
    xgc.write_text(ctxt.replace(old_lkp, new_lkp, 1), encoding="utf-8")

    drm_c = drm_dir / "xf86drm.c"
    dtxt = drm_c.read_text(encoding="utf-8")
    old_close = "    drmHashDelete(drmHashTable, key);\n    drmFree(entry);\n\n    return close(fd);\n}"
    new_close = (
        "    drmHashDelete(drmHashTable, key);\n"
        "    drmFree(entry);\n"
        "\n"
        "#ifdef __APPLE__\n"
        "    drmXeGfxInvalidateFd(fd);\n"
        "#endif\n"
        "    return close(fd);\n"
        "}"
    )
    assert old_close in dtxt, f"Expected drmClose anchor not found in {drm_c}"
    drm_c.write_text(dtxt.replace(old_close, new_close, 1), encoding="utf-8")
    print("Applied lock-free remote_minor cache + EBADF self-heal + empty-lookup skip to libdrm.", flush=True)


def main():
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    drm_sha = git_shallow_clone(DRM_DIR, DRM_REPO, DRM_REV)
    wtl_sha = git_shallow_clone(WTL_DIR, WTL_REPO, WTL_XENEXT_REV)

    pdir = WTL_DIR / "userland" / "patches"
    run(["git", "-C", str(DRM_DIR), "apply", str(pdir / "libdrm-macos.patch")])
    run(["git", "-C", str(DRM_DIR), "apply", "--exclude=.cache/*", str(pdir / "libdrm-xegfx.patch")])
    patch_sandbox_xgdr_libdrm(DRM_DIR)
    patch_stale_export_fd_libdrm(DRM_DIR)
    patch_ioctl_fastpath_libdrm(DRM_DIR)

    sdk = find_sdk()
    cross_ini = write_x86_64_cross_ini(
        WORK / "x86_64-darwin.ini",
        min_ver="13.0",
        binaries={"c": "['xcrun', 'clang', '-arch', 'x86_64']"},
    )
    build_libdrm_meson(DRM_DIR, PREFIX, cross_ini, sdk)

    dylib_src = PREFIX / "lib" / "libdrm.2.dylib"
    assert dylib_src.is_file(), f"Missing built dylib: {dylib_src}"

    stage_dir = WORK / "libdrm-flmh-xgdr"
    stage_dir.mkdir(parents=True, exist_ok=True)
    dylib = stage_dir / "libdrm.2.dylib"
    shutil.copy2(dylib_src, dylib)
    run(["install_name_tool", "-id", INSTALL_ID, str(dylib)])
    codesign_bundle(dylib)

    req_exports = set(LIBDRM_REQUIRED_EXPORTS) | REQUIRED_NEW_EXPORTS
    raw, exports = verify_macho_dylib(dylib, INSTALL_ID, req_exports, REQUIRED_STRINGS)

    zip_sha = zip_and_sha256(stage_dir, DIST / "libdrm-flmh-xgdr.zip")
    write_report(
        DIST / "LIBDRM-REPORT.json",
        {
            "drm_sha": drm_sha,
            "wtl_sha": wtl_sha,
            "install_id": INSTALL_ID,
            "sdk_used": str(sdk),
            "toolchain": toolchain_info(sdk),
            "binary_size": len(raw),
            "binary_sha256": hashlib.sha256(raw).hexdigest(),
            "zip_sha256": zip_sha,
            "exported_symbol_count": len(exports),
            "required_exports_verified": len(req_exports),
            "undefined_symbol_count": len(nm_undef_symbols(dylib)),
            "required_strings_verified": [s.decode("utf-8") for s in REQUIRED_STRINGS],
        },
        banner="=== LIBDRM-REPORT.json ===",
    )


if __name__ == "__main__":
    main()
