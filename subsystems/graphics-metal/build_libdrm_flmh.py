#!/usr/bin/env python3
"""Build libdrm with sandbox XGDR, stale-fd eviction and cached ioctl dispatch."""
from pathlib import Path
import hashlib
import os
import shutil
import sys
_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from _ci_lib import (
    build_libdrm_meson, codesign_bundle, find_sdk, git_shallow_clone, manifest_upstream, nm_undef_symbols,
    run, toolchain_info, verify_macho_dylib, write_report, write_x86_64_cross_ini, zip_and_sha256,
)
ROOT = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("FLMH_GRAPHICS_CACHE", ROOT)).resolve()
WORK = CACHE / "build_libdrm"
DRM_DIR = WORK / "drm"
WTL_DIR = WORK / "WTLIntelGfx"
PREFIX = WORK / "prefix"
DIST = CACHE / "dist"

DRM_REPO, DRM_REV = manifest_upstream("libdrm")
WTL_REPO, WTL_XENEXT_REV = manifest_upstream("wtl_intel_gfx_xenext")
INSTALL_ID = "@loader_path/libdrm.2.dylib"

# Standalone required libdrm ABI exports (decoupled from legacy baseline_xegfxaccel_symbols.json).
LIBDRM_REQUIRED_EXPORTS = frozenset({
    "_drmAuthMagic", "_drmCrtcGetSequence", "_drmCrtcQueueSequence", "_drmDevicesEqual", "_drmDropMaster",
    "_drmFreeDevice", "_drmFreeDevices", "_drmFreeVersion", "_drmGetCap", "_drmGetDevice2",
    "_drmGetDevices2", "_drmGetVersion", "_drmHandleEvent", "_drmIoctl", "_drmIsMaster",
    "_drmModeAddFB2WithModifiers", "_drmModeAtomicAddProperty", "_drmModeAtomicAlloc",
    "_drmModeAtomicCommit", "_drmModeAtomicFree", "_drmModeConnectorSetProperty",
    "_drmModeCreatePropertyBlob", "_drmModeFreeConnector", "_drmModeFreeCrtc", "_drmModeFreeEncoder",
    "_drmModeFreeObjectProperties", "_drmModeFreePlane", "_drmModeFreePlaneResources",
    "_drmModeFreeProperty", "_drmModeFreePropertyBlob", "_drmModeFreeResources", "_drmModeGetConnector",
    "_drmModeGetConnectorCurrent", "_drmModeGetCrtc", "_drmModeGetEncoder", "_drmModeGetPlane",
    "_drmModeGetPlaneResources", "_drmModeGetProperty", "_drmModeGetPropertyBlob", "_drmModeGetResources",
    "_drmModeObjectGetProperties", "_drmModeRmFB", "_drmNmxMmap", "_drmNmxMunmap", "_drmPrimeFDToHandle",
    "_drmSetClientCap", "_drmSetMaster", "_drmSyncobjCreate", "_drmSyncobjDestroy",
    "_drmSyncobjExportSyncFile", "_drmSyncobjFDToHandle", "_drmSyncobjHandleToFD",
    "_drmSyncobjImportSyncFile", "_drmSyncobjQuery2", "_drmSyncobjReset", "_drmSyncobjSignal",
    "_drmSyncobjTimelineSignal", "_drmSyncobjTimelineWait", "_drmSyncobjTransfer", "_drmSyncobjWait",
    "_drmXeGfxOpen",
})
REQUIRED_NEW_EXPORTS = {
    "_drmXeGfxIsVirtualHandle", "_drmXeGfxClose", "_drmXeGfxDup", "_drmXeGfxSameDevice",
    "_drmXeGfxRawIoctl", "_drmXeGfxVirtualMinor", "_drmXeGfxProbeRenderPciInfo",
}
REQUIRED_STRINGS = [
    b"NVMTL_SANDBOX_XGDR", b"XEMTL_SANDBOX_XGDR", b"/Library/GPUBundles/nvmtl/enable-sandbox-xgdr",
    b"/Library/GPUBundles/xemtl/enable-sandbox-xgdr", b"/dev/dri/renderD128",
]

XG_TRANSPORT = r"""static io_connect_t xg_open_client(void)
{
    io_connect_t client = 0;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("NMXAccel"));
    if (svc) {
        if (IOServiceOpen(svc, mach_task_self(), 0x58474452u, &client) != KERN_SUCCESS)
            client = 0;
        IOObjectRelease(svc);
    }
    return client;
}

static void conn_open(void)
{
    xg_conn = xg_open_client();
}

static int xg_client_ioctl(io_connect_t client, int minor, unsigned long request, void *arg)
{
    uint64_t in[3] = { (uint64_t)minor, request, (uintptr_t)arg }, out;
    do {
        uint32_t n = 1;
        out = EIO;
        kern_return_t kr = IOConnectCallScalarMethod(client, 0, in, 3, &out, &n);
        if (kr != KERN_SUCCESS || n != 1) {
            errno = EIO;
            return -1;
        }
    } while (out == EINTR || out == EAGAIN);
    if (out)
        errno = (int)out;
    return out ? -1 : 0;
}

static int remote_ioctl(int minor, unsigned long request, void *arg)
{
    pthread_once(&xg_conn_once, conn_open);
    if (!xg_conn) {
        errno = ENOTTY;
        return -1;
    }
    return xg_client_ioctl(xg_conn, minor, request, arg);
}

"""

XG_CACHE = r"""/*
 * Nonnegative slots cache O_RDONLY remote minors. For denied O_RDWR
 * ioctls, cache only the fallback decision: dup2 can replace the fd.
 */
#define XG_RCACHE_MAX 1024
#define XG_RCACHE_FALLBACK (-3)
#define XG_RCACHE_UNSET (-2)
#define XG_RCACHE_LOCAL (-1)
static _Atomic int xg_rcache[XG_RCACHE_MAX];

static void xg_rcache_reset_all(void)
{
    int i;
    for (i = 0; i < XG_RCACHE_MAX; i++)
        atomic_store_explicit(&xg_rcache[i], XG_RCACHE_UNSET, memory_order_relaxed);
}

static inline void xg_rcache_set(int fd, int val)
{
    if ((unsigned)fd < XG_RCACHE_MAX)
        atomic_store_explicit(&xg_rcache[fd], val, memory_order_release);
}

static inline void xg_rcache_invalidate(int fd)
{
    if ((unsigned)fd < XG_RCACHE_MAX)
        atomic_store_explicit(&xg_rcache[fd], XG_RCACHE_UNSET, memory_order_release);
}

static int xg_sandbox_xgdr_enabled(void)
{
    const char *env = getenv("NVMTL_SANDBOX_XGDR");
    if (env != NULL)
        return env[0] == '1';
    env = getenv("XEMTL_SANDBOX_XGDR");
    if (env != NULL)
        return env[0] == '1';
    return access("/Library/GPUBundles/nvmtl/enable-sandbox-xgdr", F_OK) == 0 ||
           access("/Library/GPUBundles/xemtl/enable-sandbox-xgdr", F_OK) == 0;
}

"""

XG_HANDLES = r"""/* Keep the whole namespace reserved even for stale handles. Never wrap a
 * generation: exhausted slots retire rather than alias an old reference. */
#define XG_VHANDLE_BASE 0x40000000
#define XG_SLOTS 32
struct xg_slot {
    int handle, minor;
    unsigned generation, open_refs, in_flight;
    int closing;
    pid_t owner;
    io_connect_t client;
};
static struct xg_slot xg_slots[XG_SLOTS];
static pthread_mutex_t xg_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t xg_drained = PTHREAD_COND_INITIALIZER;

static int xg_atfork_error;

/* drop() can enter raw_ioctl while holding the export lock. Never reverse
 * this order, and never call IOKit or dispose of a parent's rights in child. */
static void xg_atfork_prepare(void)
{
    pthread_mutex_lock(&xg_lock);
    pthread_mutex_lock(&xg_mutex);
}

static void xg_atfork_parent(void)
{
    pthread_mutex_unlock(&xg_mutex);
    pthread_mutex_unlock(&xg_lock);
}

static void xg_atfork_child(void)
{
    xg_mutex = (pthread_mutex_t)PTHREAD_MUTEX_INITIALIZER;
    xg_drained = (pthread_cond_t)PTHREAD_COND_INITIALIZER;
    xg_lock = (pthread_mutex_t)PTHREAD_MUTEX_INITIALIZER;
    for (unsigned i = 0; i < XG_SLOTS; i++) {
        /* Keep only the generation so inherited tokens cannot alias new ones. */
        xg_slots[i] = (struct xg_slot){ .generation = xg_slots[i].generation };
    }
    xg_n = 0;
    atomic_store_explicit(&xg_n_atomic, 0, memory_order_relaxed);
    xg_rcache_reset_all();
    xg_conn = 0;
    xg_conn_once = (pthread_once_t)PTHREAD_ONCE_INIT;
}

/* Once per loaded image, before even the first stale-handle lookup. */
__attribute__((constructor)) static void xg_init(void)
{
    xg_rcache_reset_all();
    xg_atfork_error = pthread_atfork(xg_atfork_prepare, xg_atfork_parent, xg_atfork_child);
}

drm_public int drmXeGfxIsVirtualHandle(int fd)
{
    return fd >= XG_VHANDLE_BASE;
}

static struct xg_slot *xg_lookup_locked(int fd)
{
    if (!drmXeGfxIsVirtualHandle(fd))
        return NULL;
    unsigned id = fd - XG_VHANDLE_BASE;
    struct xg_slot *s = &xg_slots[id % XG_SLOTS];
    return s->handle == fd && s->generation == id / XG_SLOTS &&
           s->open_refs && !s->closing && s->owner == getpid() ? s : NULL;
}

drm_public int drmXeGfxVirtualMinor(int fd)
{
    if (!drmXeGfxIsVirtualHandle(fd))
        return -1;
    pthread_mutex_lock(&xg_mutex);
    struct xg_slot *s = xg_lookup_locked(fd);
    int minor = s ? s->minor : -1;
    pthread_mutex_unlock(&xg_mutex);
    if (minor < 0)
        errno = EBADF;
    return minor;
}

drm_public int drmXeGfxSameDevice(int a, int b)
{
    if (drmXeGfxIsVirtualHandle(a) || drmXeGfxIsVirtualHandle(b))
        return a == b && drmXeGfxVirtualMinor(a) >= 0;
    struct stat sa, sb;
    return a == b || (fstat(a, &sa) == 0 && fstat(b, &sb) == 0 && sa.st_rdev == sb.st_rdev);
}

/* Dup retains the same token. Every successful retain requires one close. */
drm_public int drmXeGfxDup(int fd)
{
    if (!drmXeGfxIsVirtualHandle(fd)) {
        int copy = fcntl(fd, F_DUPFD_CLOEXEC, 0);
        if (copy >= 0)
            xg_rcache_invalidate(copy);
        return copy;
    }
    pthread_mutex_lock(&xg_mutex);
    struct xg_slot *s = xg_lookup_locked(fd);
    int err = !s ? EBADF : s->open_refs == UINT_MAX ? EMFILE : 0;
    if (!err)
        s->open_refs++;
    pthread_mutex_unlock(&xg_mutex);
    if (err)
        errno = err;
    return err ? -1 : fd;
}

static int xg_release_minor(io_connect_t client, int minor)
{
    uint64_t in = minor, out = EIO;
    uint32_t n = 1;
    kern_return_t kr = IOConnectCallScalarMethod(client, 21, &in, 1, &out, &n);
    int err = kr != KERN_SUCCESS || n != 1 ? EIO : (int)out;
    if (IOServiceClose(client) != KERN_SUCCESS && !err)
        err = EIO;
    if (err)
        errno = err;
    return err ? -1 : 0;
}

drm_public int drmXeGfxClose(int fd)
{
    if (!drmXeGfxIsVirtualHandle(fd)) {
        xg_rcache_invalidate(fd);
        return close(fd);
    }
    int old_cancel, ret = 0, err = 0;
    pthread_setcancelstate(PTHREAD_CANCEL_DISABLE, &old_cancel);
    pthread_mutex_lock(&xg_mutex);
    struct xg_slot *s = xg_lookup_locked(fd);
    if (!s) {
        err = EBADF;
        ret = -1;
    } else if (--s->open_refs == 0) {
        s->closing = 1;
        while (s->in_flight)
            pthread_cond_wait(&xg_drained, &xg_mutex);
        pthread_mutex_unlock(&xg_mutex);

        ret = xg_release_minor(s->client, s->minor);
        err = errno;
        pthread_mutex_lock(&xg_mutex);
        *s = (struct xg_slot){ .generation = s->generation };
    }
    pthread_mutex_unlock(&xg_mutex);
    pthread_setcancelstate(old_cancel, NULL);
    if (ret)
        errno = err;
    return ret;
}

static int xg_virtual_open(void)
{
    if (xg_atfork_error) {
        errno = xg_atfork_error;
        return -1;
    }
    if (!xg_sandbox_xgdr_enabled()) {
        errno = EPERM;
        return -1;
    }
    /* Separate from WTL's read-only devfs client. Even if selector 21
     * fails, clientClose can reclaim this open without affecting peers. */
    io_connect_t client = xg_open_client();
    if (!client) {
        errno = EPERM;
        return -1;
    }
    uint64_t out[2] = { EIO, ~0ULL };
    uint32_t n = 2;
    kern_return_t kr = IOConnectCallScalarMethod(client, 20, NULL, 0, out, &n);
    if (kr != KERN_SUCCESS || n != 2 || out[0] || out[1] > INT_MAX) {
        IOServiceClose(client);
        errno = kr == KERN_SUCCESS && n == 2 && out[0] ? (int)out[0] : EIO;
        return -1;
    }

    pthread_mutex_lock(&xg_mutex);
    for (unsigned i = 0; i < XG_SLOTS; i++) {
        struct xg_slot *s = &xg_slots[i];
        if (s->open_refs || s->closing ||
            s->generation >= (INT_MAX - XG_VHANDLE_BASE) / XG_SLOTS)
            continue;
        unsigned gen = s->generation + 1;
        int handle = XG_VHANDLE_BASE + gen * XG_SLOTS + i;
        *s = (struct xg_slot){ .handle = handle, .generation = gen,
            .minor = (int)out[1], .open_refs = 1, .owner = getpid(), .client = client };
        pthread_mutex_unlock(&xg_mutex);
        return handle;
    }
    pthread_mutex_unlock(&xg_mutex);
    xg_release_minor(client, (int)out[1]);
    errno = EMFILE;
    return -1;
}

static int xg_virtual_ioctl(int fd, unsigned long request, void *arg)
{
    pthread_mutex_lock(&xg_mutex);
    struct xg_slot *s = xg_lookup_locked(fd);
    if (!s || s->in_flight == UINT_MAX) {
        pthread_mutex_unlock(&xg_mutex);
        errno = s ? EBUSY : EBADF;
        return -1;
    }
    s->in_flight++;
    pthread_mutex_unlock(&xg_mutex);

    int ret = xg_client_ioctl(s->client, s->minor, request, arg);
    int saved = errno;
    pthread_mutex_lock(&xg_mutex);
    if (--s->in_flight == 0 && s->closing)
        pthread_cond_broadcast(&xg_drained);
    pthread_mutex_unlock(&xg_mutex);
    errno = saved;
    return ret;
}
"""

XG_MINOR = r"""static int devfs_chr_minor(int fd)
{
    struct stat st;

    if (fd < 0 || fstat(fd, &st) != 0)
        return -1;
    if (!S_ISCHR(st.st_mode))
        return -1;
    if ((st.st_rdev & XG_FD_INST_FLAG) == 0)
        return -1;
    return (int)(st.st_rdev & 0xffffff);
}

static int remote_minor_slow(int fd)
{
    int m = devfs_chr_minor(fd);
    if (m < 0)
        return -1;
    int fl = fcntl(fd, F_GETFL);
    if (fl == -1)
        return -1;
    if ((fl & O_ACCMODE) != O_RDONLY) {
        xg_rcache_set(fd, XG_RCACHE_LOCAL);
        return -1;
    }
    xg_rcache_set(fd, m);
    return m;
}

"""

XG_RAW = r"""drm_private void drmXeGfxInvalidateFd(int fd)
{
    xg_rcache_invalidate(fd);
}

drm_public int drmXeGfxRawIoctl(int fd, unsigned long request, void *arg)
{
    int ret, cached = XG_RCACHE_UNSET, minor;

    if (drmXeGfxIsVirtualHandle(fd)) {
        if (request == DRM_IOCTL_PRIME_HANDLE_TO_FD || request == DRM_IOCTL_PRIME_FD_TO_HANDLE ||
            request == DRM_IOCTL_SYNCOBJ_HANDLE_TO_FD || request == DRM_IOCTL_SYNCOBJ_FD_TO_HANDLE ||
            request == DRM_IOCTL_SYNCOBJ_EVENTFD || request == XG_DMA_BUF_IOCTL_EXPORT_SYNC_FILE ||
            request == XG_DMA_BUF_IOCTL_IMPORT_SYNC_FILE) {
            errno = EOPNOTSUPP;
            return -1;
        }
        return xg_virtual_ioctl(fd, request, arg);
    }
    if ((unsigned)fd < XG_RCACHE_MAX)
        cached = atomic_load_explicit(&xg_rcache[fd], memory_order_acquire);
    if (cached == XG_RCACHE_FALLBACK) {
        minor = devfs_chr_minor(fd);
        if (minor >= 0)
            return remote_ioctl(minor, request, arg);
        xg_rcache_invalidate(fd);
        goto local_ioctl;
    }
    minor = (cached != XG_RCACHE_UNSET) ? cached : remote_minor_slow(fd);
    if (minor >= 0) {
        ret = remote_ioctl(minor, request, arg);
        if (ret == -1 && cached >= 0 && (errno == EBADF || errno == ENXIO || errno == ENODEV)) {
            xg_rcache_invalidate(fd);
            minor = remote_minor_slow(fd);
            if (minor >= 0 && minor != cached)
                return remote_ioctl(minor, request, arg);
            if (minor < 0)
                goto local_ioctl;
        }
        return ret;
    }
local_ioctl:
    do {
        ret = ioctl(fd, request, arg);
    } while (ret == -1 && (errno == EINTR || errno == EAGAIN));
    if (ret == -1 && (errno == EPERM || errno == EACCES)) {
        int saved = errno;
        minor = devfs_chr_minor(fd);
        if (minor >= 0) {
            xg_rcache_set(fd, XG_RCACHE_FALLBACK);
            return remote_ioctl(minor, request, arg);
        }
        errno = saved;
    } else if (ret == -1 && cached == XG_RCACHE_LOCAL && (errno == EBADF || errno == ENOTTY)) {
        xg_rcache_invalidate(fd);
        minor = remote_minor_slow(fd);
        if (minor >= 0)
            return remote_ioctl(minor, request, arg);
    }
    return ret;
}
"""

XG_OPEN = r"""drm_public int drmXeGfxProbeRenderPciInfo(void *pinfo_out, unsigned long ioctl_cmd)
{
    int fd = xg_virtual_open();
    if (fd < 0)
        return -1;
    int ret = xg_virtual_ioctl(fd, ioctl_cmd, pinfo_out);
    int saved = errno;
    int rc = drmXeGfxClose(fd);
    if (ret)
        errno = saved;
    return ret ? ret : rc;
}

drm_public int drmXeGfxOpen(const char *path, int flags)
{
    int fd = open(path, flags);
    if (fd < 0 && (errno == EPERM || errno == EACCES) && (flags & O_ACCMODE) == O_RDWR)
        fd = open(path, (flags & ~O_ACCMODE) | O_RDONLY);
    if (fd >= 0) {
        xg_rcache_invalidate(fd);
        return fd;
    }
    static const char prefix[] = "/dev/dri/renderD";
    if ((errno == EPERM || errno == EACCES) && path &&
        !strncmp(path, prefix, sizeof(prefix) - 1)) {
        const char *suffix = path + sizeof(prefix) - 1;
        if (*suffix && !suffix[strspn(suffix, "0123456789")])
            return xg_virtual_open();
    }
    return -1;
}
"""

def patch_device_enumeration(dtxt: str) -> str:
    start = dtxt.index("drm_public int drmGetDevices2(")
    end = dtxt.index("\n}", start)
    body = dtxt[start:end]
    denied = "    if (!sysdir)\n        return -errno;"
    closed = "    closedir(sysdir);"
    assert body.count(denied) == body.count(closed) == 1, "Unexpected drmGetDevices2 layout"
    body = body.replace(denied, r"""    if (!sysdir) {
#ifdef __APPLE__
        if (errno == EPERM || errno == EACCES)
            return drmXeGfxProbeDevices(devices, max_devices, false);
#endif
        return -errno;
    }""")
    body = body.replace(closed, closed + r"""
#ifdef __APPLE__
    if (device_count == 0)
        return drmXeGfxProbeDevices(devices, max_devices, true);
#endif""")
    helper = r"""#ifdef __APPLE__
static int drmXeGfxProbeDevices(drmDevicePtr devices[], int max_devices, bool empty_dir)
{
    struct drm_pciinfo pinfo;
    memclear(pinfo);
    if (drmXeGfxProbeRenderPciInfo(&pinfo, DRM_IOCTL_GET_PCIINFO) != 0)
        return empty_dir ? 0 : -errno;
    if (!devices)
        return 1;
    if (max_devices <= 0)
        return 0;
    int ret = drmXeGfxBuildVirtualDevice(&pinfo, true, &devices[0]);
    return ret ? ret : 1;
}
#endif

"""
    return dtxt[:start] + helper + body + dtxt[end:]


def patch_sandbox_xgdr_libdrm(drm_dir: Path):
    """Add XGDR render handles and device discovery to WTL libdrm."""
    hdr = drm_dir / "xf86drm_xegfx.h"
    htxt = hdr.read_text(encoding="utf-8")
    old_h = "int drmXeGfxOpen(const char *path, int flags);\n"
    new_h = (
        old_h
        + "int drmXeGfxIsVirtualHandle(int fd);\n"
        + "int drmXeGfxClose(int fd);\n"
        + "int drmXeGfxDup(int fd);\n"
        + "int drmXeGfxSameDevice(int a, int b);\n"
        + "int drmXeGfxVirtualMinor(int fd);\n"
        + "int drmXeGfxProbeRenderPciInfo(void *pinfo_out, unsigned long ioctl_cmd);\n"
    )
    assert old_h in htxt, f"Expected drmXeGfxOpen prototype not found in {hdr}"
    hdr.write_text(htxt.replace(old_h, new_h, 1), encoding="utf-8")
    xgc = drm_dir / "xf86drm_xegfx.c"
    ctxt = xgc.read_text(encoding="utf-8")
    old_inc = "#include <stdint.h>\n#include <stdlib.h>\n"
    new_inc = "#include <limits.h>\n#include <stdatomic.h>\n#include <stdint.h>\n#include <stdlib.h>\n#include <string.h>\n"
    assert old_inc in ctxt, f"Expected includes not found in {xgc}"
    ctxt = ctxt.replace(old_inc, new_inc, 1)
    old_lock = "static int xg_n, xg_cap;\nstatic pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;\n"
    new_lock = (
        "static int xg_n, xg_cap;\n"
        "static _Atomic int xg_n_atomic;\n"
        "static pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;\n"
    )
    assert old_lock in ctxt, f"Expected xg_lock anchor not found in {xgc}"
    ctxt = ctxt.replace(old_lock, new_lock, 1)
    start = ctxt.index("static void conn_open(void)")
    end = ctxt.index("drm_public int drmXeGfxRawIoctl", start)
    ctxt = ctxt[:start] + XG_TRANSPORT + XG_CACHE + XG_HANDLES + XG_MINOR + ctxt[end:]
    start = ctxt.index("/* open(2), falling back")
    end = ctxt.index("#define raw_ioctl", start)
    ctxt = ctxt[:start] + XG_OPEN + ctxt[end:]
    start = ctxt.index("static int same_file(")
    end = ctxt.index("\n}", start)
    ctxt = ctxt[:start] + "static int same_file(int a, int b)\n{\n    return drmXeGfxSameDevice(a, b);" + ctxt[end:]
    # Do not let an old PRIME entry intercept VM_CREATE (pipe fd + inode reuse).
    anchor = "    if (lookup(fd, &e)) {"
    assert ctxt.count(anchor) == 1
    ctxt = ctxt.replace(anchor, "    if (drmXeGfxIsVirtualHandle(fd))\n        return 0;\n" + anchor)
    xgc.write_text(ctxt, encoding="utf-8")
    drm_c = drm_dir / "xf86drm.c"
    dtxt = drm_c.read_text(encoding="utf-8")
    old_d1 = (
        "drm_public int drmGetDevice2(int fd, uint32_t flags, drmDevicePtr *device)\n{\n    struct stat sbuf;\n"
        "\n"
        "    if (fd == -1)\n        return -EINVAL;\n"
    )
    new_d1 = (
        "#ifdef __APPLE__\n"
        "static int drmXeGfxBuildVirtualDevice(const struct drm_pciinfo *pinfo,\n"
        "                                      bool fetch_deviceinfo,\n"
        "                                      drmDevicePtr *device)\n{\n    drmDevicePtr dev;\n"
        "    char *addr;\n\n"
        "    dev = drmDeviceAlloc(DRM_NODE_RENDER, \"/dev/dri/renderD128\",\n"
        "                         sizeof(drmPciBusInfo), sizeof(drmPciDeviceInfo), &addr);\n"
        "    if (!dev)\n        return -ENOMEM;\n\n"
        "    dev->bustype = DRM_BUS_PCI;\n    dev->businfo.pci = (drmPciBusInfoPtr)addr;\n"
        "    dev->businfo.pci->domain = pinfo->domain;\n    dev->businfo.pci->bus = pinfo->bus;\n"
        "    dev->businfo.pci->dev = pinfo->dev;\n    dev->businfo.pci->func = pinfo->func;\n\n"
        "    if (fetch_deviceinfo) {\n        addr += sizeof(drmPciBusInfo);\n"
        "        dev->deviceinfo.pci = (drmPciDeviceInfoPtr)addr;\n"
        "        dev->deviceinfo.pci->vendor_id = pinfo->vendor_id;\n"
        "        dev->deviceinfo.pci->device_id = pinfo->device_id;\n"
        "        dev->deviceinfo.pci->subvendor_id = pinfo->subvendor_id;\n"
        "        dev->deviceinfo.pci->subdevice_id = pinfo->subdevice_id;\n"
        "        dev->deviceinfo.pci->revision_id = pinfo->revision_id;\n    }\n\n"
        "    *device = dev;\n    return 0;\n}\n"
        "#endif\n\n"
        + old_d1
        + "\n"
        + "#ifdef __APPLE__\n"
        + "    if (drmXeGfxIsVirtualHandle(fd)) {\n"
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
    dtxt = patch_device_enumeration(dtxt)
    old_d3 = "drm_public char *drmGetDeviceNameFromFd2(int fd)\n{\n"
    new_d3 = (
        "drm_public char *drmGetDeviceNameFromFd2(int fd)\n{\n"
        "#ifdef __APPLE__\n"
        "    if (drmXeGfxIsVirtualHandle(fd))\n        return drmXeGfxVirtualMinor(fd) < 0 ? NULL : strdup(\"/dev/dri/renderD128\");\n"
        "#endif\n"
    )
    assert old_d3 in dtxt, f"Expected drmGetDeviceNameFromFd2 anchor not found in {drm_c}"
    drm_c.write_text(dtxt.replace(old_d3, new_d3, 1), encoding="utf-8")
    print("Applied pipe-free XGDR handles and device discovery.", flush=True)

def patch_stale_export_fd_libdrm(drm_dir: Path):
    """Port ArrowWhatever 0032: evict stale pipe-fd entries on reuse in new_efd()."""
    xgc = drm_dir / "xf86drm_xegfx.c"
    ctxt = xgc.read_text(encoding="utf-8")
    old = (
        "    /* stand-ins the caller has closed since: their numbers now name something else, or nothing */\n"
        "    for (i = xg_n - 1; i >= 0; i--)\n        if (!still_ours(&xg_tab[i]))\n            drop(i);\n"
    )
    new = (
        "    /*\n     * ArrowWhatever 0032: XNU assigns pipes VM_KERNEL_ADDRHASH(pipe), so closing and\n"
        "     * recreating a pipe can reuse both fd number and (dev, ino), leaving lookup() returning\n"
        "     * a stale GEM/syncobj handle. Always evict any entry with the newly returned fd.\n     */\n"
        "    for (i = xg_n - 1; i >= 0; i--)\n        if (xg_tab[i].fd == e.fd || !still_ours(&xg_tab[i]))\n"
        "            drop(i);\n"
    )
    assert old in ctxt, f"Expected new_efd() stale-entry sweep not found in {xgc}"
    xgc.write_text(ctxt.replace(old, new, 1), encoding="utf-8")
    print("Applied ArrowWhatever 0032 stale pipe-fd eviction in new_efd().", flush=True)

def patch_ioctl_fastpath_libdrm(drm_dir: Path):
    """Keep devfs caching and invalidate it on close. Virtual handles never use this cache."""
    hdr = drm_dir / "xf86drm_xegfx.h"
    htxt = hdr.read_text(encoding="utf-8")
    old_h = "int drmXeGfxProbeRenderPciInfo(void *pinfo_out, unsigned long ioctl_cmd);\n"
    new_h = old_h + "void drmXeGfxInvalidateFd(int fd);\n"
    assert old_h in htxt, f"Expected prototype anchor not found in {hdr}"
    hdr.write_text(htxt.replace(old_h, new_h, 1), encoding="utf-8")
    xgc = drm_dir / "xf86drm_xegfx.c"
    ctxt = xgc.read_text(encoding="utf-8")
    old_raw = (
        "drm_public int drmXeGfxRawIoctl(int fd, unsigned long request, void *arg)\n{\n"
        "    int ret, minor = remote_minor(fd);\n\n"
        "    if (minor >= 0)\n        return remote_ioctl(minor, request, arg);\n    do {\n"
        "        ret = ioctl(fd, request, arg);\n"
        "    } while (ret == -1 && (errno == EINTR || errno == EAGAIN));\n    return ret;\n}\n"
    )
    assert old_raw in ctxt, f"Expected drmXeGfxRawIoctl anchor not found in {xgc}"
    ctxt = ctxt.replace(old_raw, XG_RAW, 1)
    old_drop = "    xg_tab[i] = xg_tab[--xg_n];\n}"
    new_drop = "    xg_tab[i] = xg_tab[--xg_n];\n    atomic_store_explicit(&xg_n_atomic, xg_n, memory_order_release);\n}"
    assert old_drop in ctxt, f"Expected drop() anchor not found in {xgc}"
    ctxt = ctxt.replace(old_drop, new_drop, 1)
    old_ins = "    xg_tab[xg_n++] = e;\n    pthread_mutex_unlock(&xg_lock);"
    new_ins = (
        "    xg_tab[xg_n++] = e;\n    atomic_store_explicit(&xg_n_atomic, xg_n, memory_order_release);\n"
        "    pthread_mutex_unlock(&xg_lock);"
    )
    assert old_ins in ctxt, f"Expected new_efd() insert anchor not found in {xgc}"
    ctxt = ctxt.replace(old_ins, new_ins, 1)
    old_lkp = (
        "static int lookup(int fd, struct xg_efd *out)\n{\n    int i, found = 0;\n\n"
        "    pthread_mutex_lock(&xg_lock);\n"
    )
    new_lkp = (
        "static int lookup(int fd, struct xg_efd *out)\n{\n    int i, found = 0;\n\n"
        "    if (atomic_load_explicit(&xg_n_atomic, memory_order_acquire) == 0)\n        return 0;\n"
        "    pthread_mutex_lock(&xg_lock);\n"
    )
    assert old_lkp in ctxt, f"Expected lookup() anchor not found in {xgc}"
    xgc.write_text(ctxt.replace(old_lkp, new_lkp, 1), encoding="utf-8")
    drm_c = drm_dir / "xf86drm.c"
    dtxt = drm_c.read_text(encoding="utf-8")
    old_close = "    drmHashDelete(drmHashTable, key);\n    drmFree(entry);\n\n    return close(fd);\n}"
    new_close = (
        "    drmHashDelete(drmHashTable, key);\n    drmFree(entry);\n\n"
        "#ifdef __APPLE__\n    drmXeGfxInvalidateFd(fd);\n"
        "#endif\n    return close(fd);\n}"
    )
    assert old_close in dtxt, f"Expected drmClose anchor not found in {drm_c}"
    drm_c.write_text(dtxt.replace(old_close, new_close, 1), encoding="utf-8")
    print("Applied devfs ioctl cache and virtual dispatch to libdrm.", flush=True)

def patch_darwin_consumers(drm_dir: Path) -> None:
    """Keep devfs-only operations and fallback syscalls off reserved tokens."""
    def edit(name, before, after, count=1):
        path = drm_dir / name
        txt = path.read_text(encoding="utf-8")
        assert txt.count(before) == count, (name, before)
        path.write_text(txt.replace(before, after), encoding="utf-8")

    edit("meson.build", "install_headers('libsync.h',", "install_headers('xf86drm_xegfx.h', 'libsync.h',")
    drm = "xf86drm.c"
    for signature, body in (
        ("drmClose(int fd)", "return drmXeGfxClose(fd);"),
        ("drmGetKeyFromFd(int fd)", "return (unsigned long)fd;"),
        ("drmGetDeviceNameFromFd(int fd)", "return drmGetDeviceNameFromFd2(fd);"),
        ("drmGetNodeTypeFromFd(int fd)", "return drmXeGfxVirtualMinor(fd) < 0 ? -1 : DRM_NODE_RENDER;"),
        ("drmGetMinorNameForFD(int fd, int type)",
         "return type == DRM_NODE_RENDER ? drmGetDeviceNameFromFd2(fd) : NULL;"),
    ):
        anchor = signature + "\n{\n"
        edit(drm, anchor, anchor + "#ifdef __APPLE__\n    if (drmXeGfxIsVirtualHandle(fd))\n        " + body + "\n#endif\n")
    edit(drm, "#define xg_open drmXeGfxOpen", "#define xg_open drmXeGfxOpen\n#define xg_close drmXeGfxClose")
    edit(drm, "#define xg_open open", "#define xg_open open\n#define xg_close close")
    edit(drm, "            close(fd);\n        }\n    }", "            xg_close(fd);\n        }\n    }", 2)
    # drmAvailable and both PCI probes own drmOpenMinor results. Preserve
    # the ioctl failure even if releasing the virtual minor also fails.
    edit(drm, "    close(fd);\n\n    return retval;", "    xg_close(fd);\n\n    return retval;")
    edit(drm, """    if (drmIoctl(fd, DRM_IOCTL_GET_PCIINFO, &pinfo)) {
        close(fd);
        return -errno;
    }
    close(fd);""", """    if (drmIoctl(fd, DRM_IOCTL_GET_PCIINFO, &pinfo)) {
        int saved = errno;
        xg_close(fd);
        return -saved;
    }
    xg_close(fd);""", 2)
    edit(drm, "    *address = drm_mmap(", """#ifdef __APPLE__
    if (drmXeGfxIsVirtualHandle(fd)) {
        errno = EOPNOTSUPP;
        return -errno;
    }
#endif
    *address = drm_mmap(""")
    for call in ("ioctl( fd, DRM_IOCTL_DMA, &dma )", "ioctl(fd, DRM_IOCTL_WAIT_VBLANK, vbl)"):
        edit(drm, call, call.replace("ioctl", "xg_ioctl"))
    edit(drm, "#define xg_close drmXeGfxClose", """#define xg_close drmXeGfxClose
#define xg_ioctl(fd, cmd, arg) (drmXeGfxIsVirtualHandle(fd) ? drmIoctl(fd, cmd, arg) : ioctl(fd, cmd, arg))""")
    edit(drm, "#define xg_close close", "#define xg_close close\n#define xg_ioctl ioctl")
    # Hold one reference from before MMAP until the matching MUNMAP completes.
    edit(drm, "    if (drmIoctl(fd, NMX_DRM_IOCTL_MMAP, &req) != 0) {", """    int virt = drmXeGfxIsVirtualHandle(fd);
    if (virt && drmXeGfxDup(fd) < 0)
        return MAP_FAILED;
    if (drmIoctl(fd, NMX_DRM_IOCTL_MMAP, &req) != 0) {
        if (virt) {
            int saved = errno;
            drmXeGfxClose(fd);
            errno = saved;
            return MAP_FAILED;
        }""")
    edit(drm, "        drmIoctl(fd, NMX_DRM_IOCTL_MUNMAP, &un);",
         "        drmIoctl(fd, NMX_DRM_IOCTL_MUNMAP, &un);\n        if (virt)\n            drmXeGfxClose(fd);")
    edit(drm, "    r = drmIoctl(m->fd, NMX_DRM_IOCTL_MUNMAP, &un);", """    r = drmIoctl(m->fd, NMX_DRM_IOCTL_MUNMAP, &un);
    if (drmXeGfxIsVirtualHandle(m->fd)) {
        int saved = errno;
        int rc = drmXeGfxClose(m->fd);
        if (r)
            errno = saved;
        else
            r = rc;
    }""")
    edit("xf86drmMode.c", '#include "xf86drm.h"', '#include "xf86drm.h"\n#include "xf86drm_xegfx.h"')
    edit("xf86drmMode.c", "\tlen = read(fd, buffer, sizeof buffer);", """#ifdef __APPLE__
    if (drmXeGfxIsVirtualHandle(fd)) {
        errno = EOPNOTSUPP;
        return -1;
    }
#endif
    len = read(fd, buffer, sizeof buffer);""")


def apply_libdrm_patches(drm_dir: Path, pdir: Path) -> None:
    for name in ("libdrm-macos.patch", "libdrm-xegfx.patch"):
        run(["git", "-C", str(drm_dir), "apply", "--exclude=.cache/*", str(pdir / name)])
    patch_sandbox_xgdr_libdrm(drm_dir)
    patch_stale_export_fd_libdrm(drm_dir)
    patch_ioctl_fastpath_libdrm(drm_dir)
    patch_darwin_consumers(drm_dir)


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    drm_sha = git_shallow_clone(DRM_DIR, DRM_REPO, DRM_REV)
    wtl_sha = git_shallow_clone(WTL_DIR, WTL_REPO, WTL_XENEXT_REV, sparse_paths=["userland/patches"])
    pdir = WTL_DIR / "userland" / "patches"
    apply_libdrm_patches(DRM_DIR, pdir)
    sdk = find_sdk()
    cross_ini = write_x86_64_cross_ini(
        WORK / "x86_64-darwin.ini", min_ver="13.0",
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
            "drm_sha": drm_sha, "wtl_sha": wtl_sha, "install_id": INSTALL_ID, "sdk_used": str(sdk),
            "toolchain": toolchain_info(sdk), "binary_size": len(raw),
            "binary_sha256": hashlib.sha256(raw).hexdigest(), "zip_sha256": zip_sha,
            "exported_symbol_count": len(exports), "required_exports_verified": len(req_exports),
            "undefined_symbol_count": len(nm_undef_symbols(dylib)),
            "required_strings_verified": [s.decode("utf-8") for s in REQUIRED_STRINGS],
        },
        banner="=== LIBDRM-REPORT.json ===",
    )

if __name__ == "__main__":
    main()
