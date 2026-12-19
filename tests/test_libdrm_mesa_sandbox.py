#!/usr/bin/env python3
"""Exercise the builder's C implementation, including failure and drain paths."""
import ctypes
import errno
import hashlib
import json
import os
import subprocess
from pathlib import Path

from _native import SANITIZE, headers, run_native
from _paths import postimage, run_cases
import build_libdrm_flmh as drm
import build_mesa_anv_flmh as mesa


def native(name, src):
    inc = headers("assert.h errno.h fcntl.h limits.h pthread.h stdatomic.h "
                  "stdbool.h stdint.h stdlib.h string.h sys/mman.h sys/stat.h sys/wait.h unistd.h")
    run_native(name, inc + src, "c", ["-std=c11", "-O1", *SANITIZE])


def test_devfs_fallback():
    native("devfs_fallback", r"""
#define drm_public
#define drm_private
#define XG_FD_INST_FLAG 0x800000
enum { DRM_IOCTL_PRIME_HANDLE_TO_FD, DRM_IOCTL_PRIME_FD_TO_HANDLE,
       DRM_IOCTL_SYNCOBJ_HANDLE_TO_FD, DRM_IOCTL_SYNCOBJ_FD_TO_HANDLE,
       DRM_IOCTL_SYNCOBJ_EVENTFD, XG_DMA_BUF_IOCTL_EXPORT_SYNC_FILE,
       XG_DMA_BUF_IOCTL_IMPORT_SYNC_FILE };
static int local_calls, remote_calls, local_error, remote_error, expected, tagged = -1;
static int drmXeGfxIsVirtualHandle(int fd) { return 0; }
static int xg_virtual_ioctl(int fd, unsigned long cmd, void *arg) { abort(); }
static int local(int fd, unsigned long cmd, void *arg) {
    ++local_calls;
    errno = local_error;
    return -1;
}
static int remote_ioctl(int minor, unsigned long cmd, void *arg) {
    assert(minor == expected && cmd == 42);
    ++remote_calls;
    errno = remote_error;
    return remote_error ? -1 : 0;
}
/* Offline, add only the instance bit to a real O_RDWR character device. */
static int node_stat(int fd, struct stat *st) {
    int rc = fstat(fd, st);
    if (!rc && fd == tagged) st->st_rdev |= XG_FD_INST_FLAG;
    return rc;
}
#define fstat(fd, st) node_stat(fd, st)
#define ioctl local
""" + drm.XG_CACHE + drm.XG_MINOR + drm.XG_RAW + r"""
int main(void) {
    xg_rcache_reset_all();
    const char *live = getenv("FLMH_TEST_XGDR_GPU");
    int gpu = live && !strcmp(live, "1");
    int fd = open(gpu ? "/dev/dri/renderD128" : "/dev/null", O_RDWR);
    assert(fd >= 0 && fd < XG_RCACHE_MAX && (fcntl(fd, F_GETFL) & O_ACCMODE) == O_RDWR);
    if (!gpu) tagged = fd;
    struct stat st;
    assert(!fstat(fd, &st) && S_ISCHR(st.st_mode) && (st.st_rdev & XG_FD_INST_FLAG));
    expected = st.st_rdev & 0xffffff;
    local_error = EPERM;
    assert(xg_rcache[fd] == XG_RCACHE_UNSET);
    assert(!drmXeGfxRawIoctl(fd, 42, NULL) && xg_rcache[fd] == XG_RCACHE_FALLBACK);
    assert(!drmXeGfxRawIoctl(fd, 42, NULL) && local_calls == 1 && remote_calls == 2);
    drmXeGfxInvalidateFd(fd);
    local_error = EINVAL;
    assert(drmXeGfxRawIoctl(fd, 42, NULL) == -1 && errno == EINVAL);
    assert(xg_rcache[fd] == XG_RCACHE_LOCAL && remote_calls == 2);
    local_error = EACCES;
    remote_error = EIO;
    assert(drmXeGfxRawIoctl(fd, 42, NULL) == -1 && errno == EIO && remote_calls == 3);
    int plain = open("/dev/null", O_RDWR);
    assert(plain >= 0 && devfs_chr_minor(plain) == -1);
    local_error = EPERM;
    assert(drmXeGfxRawIoctl(plain, 42, NULL) == -1 && errno == EPERM && remote_calls == 3);
    /* Keep the old instance live so a stale remote route would succeed. */
    assert(xg_rcache[fd] == XG_RCACHE_FALLBACK);
    int held = dup(fd), pipes[2];
    assert(held >= 0 && pipe(pipes) == 0);
    if (!gpu) tagged = held;
    assert(dup2(pipes[0], fd) == fd && devfs_chr_minor(held) == expected);
    remote_error = 0;
    local_error = ENOTTY;
    int before = local_calls;
    assert(drmXeGfxRawIoctl(fd, 42, NULL) == -1 && errno == ENOTTY);
    assert(local_calls == before + 1 && remote_calls == 3);
    assert(xg_rcache[fd] == XG_RCACHE_UNSET);
    assert(!close(held) && !close(pipes[0]) && !close(pipes[1]));
    assert(!close(plain) && !close(fd));
}
""")


def test_empty_directory():
    native("empty_dri", r"""
#include <dirent.h>
#define drm_public
#define DRM_IOCTL_GET_PCIINFO 42
#define memclear(x) memset(&(x), 0, sizeof(x))
typedef int *drmDevicePtr;
struct drm_pciinfo { int id; };
static int dir_fd, probes, builds, fail, device;
static char path[] = "/tmp/flmh-dri-XXXXXX";
static int drmXeGfxProbeRenderPciInfo(struct drm_pciinfo *p, int cmd) {
    assert(fcntl(dir_fd, F_GETFD) == -1 && errno == EBADF);
    assert(cmd == 42 && !p->id);
    ++probes;
    p->id = 1;
    return fail;
}
static int drmXeGfxBuildVirtualDevice(struct drm_pciinfo *p, bool fetch, drmDevicePtr *out) {
    assert(fetch && p->id == 1);
    ++builds;
    *out = &device;
    return 0;
}
""" + drm.patch_device_enumeration(r"""drm_public int drmGetDevices2(uint32_t flags, drmDevicePtr devices[], int max_devices)
{
    DIR *sysdir = opendir(path);
    if (!sysdir)
        return -errno;
    dir_fd = dirfd(sysdir);
    assert(dir_fd >= 0);
    int device_count = 0;
    struct dirent *dent;
    while ((dent = readdir(sysdir)))
        if (dent->d_name[0] != '.') ++device_count;
    closedir(sysdir);
    return device_count;
}
""") + r"""
int main(void) {
    assert(mkdtemp(path));
    drmDevicePtr out = NULL;
    assert(drmGetDevices2(0, NULL, 0) == 1);
    assert(!drmGetDevices2(0, &out, 0) && !out && !builds);
    assert(drmGetDevices2(0, &out, 1) == 1 && out == &device && builds == 1);
    fail = -1;
    assert(!drmGetDevices2(0, NULL, 0) && probes == 4);
    assert(!rmdir(path));
}
""")


def test_handles():
    assert mesa.libdrm.apply_libdrm_patches is drm.apply_libdrm_patches
    assert "pipe(" not in drm.XG_HANDLES + drm.XG_OPEN + drm.XG_TRANSPORT
    native("xgdr_handles", r"""
#define drm_public
#define KERN_SUCCESS 0
typedef int io_connect_t, kern_return_t;
static int opened, released, closed, fd, open_error, close_error;
static _Atomic int blocked, entered;
static io_connect_t xg_conn;
static pthread_once_t xg_conn_once = PTHREAD_ONCE_INIT;
static pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;
static int xg_n;
static _Atomic int xg_n_atomic;
static void fake_conn_open(void) { xg_conn = getpid(); }
static int xg_open_client(void) { return ++opened; }
static int IOServiceClose(int c) { ++closed; return 0; }
static int IOConnectCallScalarMethod(int c, int sel, const uint64_t *in, int nin,
                                     uint64_t *out, uint32_t *n) {
    if (!sel) {
        assert(nin == 3 && *n == 1 && in[0] == 0x800080 + c);
        ++entered;
        while (blocked) sched_yield();
        out[0] = EINVAL;
    } else if (sel == 20) {
        assert(!nin && *n == 2);
        out[0] = open_error;
        out[1] = 0x800080 + c;
    } else {
        assert(sel == 21 && nin == 1 && *n == 1 && *in == 0x800080 + c);
        ++released;
        out[0] = close_error;
    }
    return 0;
}
static int refuse(const char *path, int flags) { errno = EPERM; return -1; }
#define open refuse
""" + drm.XG_TRANSPORT[drm.XG_TRANSPORT.index("static int xg_client_ioctl"):
                       drm.XG_TRANSPORT.index("static int remote_ioctl")] + drm.XG_CACHE + drm.XG_HANDLES + drm.XG_OPEN + r"""
#undef open
static void *io(void *arg) {
    assert(xg_virtual_ioctl(fd, 0xc010647a, NULL) == -1 && errno == EINVAL);
    return NULL;
}
static void *finish(void *arg) {
    assert(!drmXeGfxClose(fd));
    pthread_testcancel();
    return NULL;
}

static _Atomic int holding, forking;
static void signal_fork(void) { forking = 1; }
static void *hold_lock(void *arg) {
    assert(!pthread_mutex_lock(&xg_mutex));
    holding = 1;
    while (!forking) sched_yield();
    usleep(10000);
    assert(!pthread_mutex_unlock(&xg_mutex));
    return NULL;
}

static void fork_full_table(const char *path, int *live) {
    pthread_t holder;
    int before = released;
    xg_rcache_set(7, 123);
    pthread_once(&xg_conn_once, fake_conn_open);
    xg_n = xg_n_atomic = 1;
    /* Prepare handlers run in reverse registration order. The helper
       holds xg_mutex until the main thread actually enters fork(). */
    assert(!pthread_atfork(signal_fork, NULL, NULL));
    assert(!pthread_create(&holder, NULL, hold_lock, NULL));
    while (!holding) sched_yield();
    pid_t pid = fork();
    assert(pid >= 0);
    if (!pid) {
        alarm(5);
        assert(!xg_n && !xg_n_atomic && !xg_conn && xg_rcache[7] == XG_RCACHE_UNSET);
        assert(!pthread_mutex_trylock(&xg_lock));
        pthread_mutex_unlock(&xg_lock);
        pthread_once(&xg_conn_once, fake_conn_open);
        assert(xg_conn == getpid());
        int child[XG_SLOTS];
        for (int i = 0; i < XG_SLOTS; i++) {
            child[i] = drmXeGfxOpen(path, O_RDWR);
            assert(drmXeGfxIsVirtualHandle(child[i]));
            assert(drmXeGfxClose(live[i]) == -1 && errno == EBADF);
        }
        assert(released == before);
        for (int i = 0; i < XG_SLOTS; i++) assert(!drmXeGfxClose(child[i]));
        assert(released == before + XG_SLOTS);
        _exit(0);
    }
    int status;
    assert(!pthread_join(holder, NULL));
    assert(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && !WEXITSTATUS(status));
    assert(xg_conn == getpid() && xg_rcache[7] == 123 && released == before);
    assert(xg_n == 1 && xg_n_atomic == 1);
    for (int i = 0; i < XG_SLOTS; i++) assert(drmXeGfxVirtualMinor(live[i]) >= 0);
}
int main(void) {
    alarm(15);
    setenv("NVMTL_SANDBOX_XGDR", "1", 1);
    const char *path = "/dev/dri/renderD128";
    assert(drmXeGfxOpen("/dev/dri/card0", O_RDWR) < 0 && !opened);
    open_error = ENFILE;
    assert(drmXeGfxOpen(path, O_RDWR) < 0 && errno == ENFILE && closed == 1);
    open_error = 0;
    fd = drmXeGfxOpen(path, O_RDWR);
    assert(drmXeGfxIsVirtualHandle(fd) && drmXeGfxVirtualMinor(fd) == 0x800082);
    int copy = drmXeGfxDup(fd);
    assert(drmXeGfxSameDevice(copy, fd) && !drmXeGfxSameDevice(fd, 1));
    assert(!drmXeGfxClose(copy) && !released);
    pthread_t workers[8], closer;
    blocked = 1;
    for (int i = 0; i < 8; ++i) assert(!pthread_create(&workers[i], NULL, io, NULL));
    while (entered < 8) sched_yield();
    assert(!pthread_create(&closer, NULL, finish, NULL));
    while (drmXeGfxVirtualMinor(fd) >= 0) sched_yield();
    assert(!released && drmXeGfxDup(fd) < 0 && errno == EBADF);
    assert(xg_virtual_ioctl(fd, 0, NULL) < 0 && errno == EBADF);
    assert(!pthread_cancel(closer));
    blocked = 0;
    for (int i = 0; i < 8; ++i) assert(!pthread_join(workers[i], NULL));
    void *result;
    assert(!pthread_join(closer, &result) && result == PTHREAD_CANCELED);
    assert(released == 1 && closed == 2);
    int live[XG_SLOTS];
    for (int i = 0; i < XG_SLOTS; ++i) {
        live[i] = drmXeGfxOpen(path, O_RDWR);
        assert(live[i] >= 0 && !drmXeGfxSameDevice(fd, live[i]));
    }
    assert(live[0] != fd && drmXeGfxClose(fd) < 0 && errno == EBADF);
    assert(drmXeGfxOpen(path, O_RDWR) < 0 && errno == EMFILE && released == 2);
    fork_full_table(path, live);
    for (int i = 1; i < XG_SLOTS; ++i) assert(!drmXeGfxClose(live[i]));
    close_error = EBADF;
    assert(drmXeGfxClose(live[0]) < 0 && errno == EBADF);
    assert(closed == opened && released + 1 == opened);
}
""")


def test_state_table():
    patch = next(p for p in mesa.MESA_PATCHES if p.name == "mesa-anv-darwin-state-table.patch")
    code = postimage(patch.read_text(), "src/intel/vulkan/anv_allocator.c", "+")
    apple = code.split("#ifdef __APPLE__\n", 1)[1].split("#else", 1)[0]
    assert apple.count("mmap(") == 1 and apple.count("munmap(") == 1
    assert not any(token in apple for token in ("ftruncate", "os_create_anonymous_file", "futex_", "memset"))
    native("anv_table", r"""
typedef int VkResult;
#define VK_SUCCESS 0
#define VK_ERROR_OUT_OF_HOST_MEMORY (-1)
#define vk_error(dev, result) (result)
#define BLOCK_POOL_MEMFD_SIZE (1ul << 30)
struct anv_device;
struct anv_free_entry { uint32_t next; struct { int64_t offset; uint32_t size, idx; void *map; } state; };
#define ANV_STATE_ENTRY_SIZE sizeof(struct anv_free_entry)
struct anv_block_state { union { struct { uint32_t next, end; }; uint64_t u64; }; };
struct anv_state_table {
    struct anv_device *device; int fd; struct anv_free_entry *map;
    uint32_t size; struct anv_block_state state;
};
static int fail, maps, unmaps;
static void *reserve(void *p, size_t len, int prot, int flags, int fd, off_t off) {
    assert(!p && !off && fd == -1 && len == BLOCK_POOL_MEMFD_SIZE);
    assert(prot == (PROT_READ|PROT_WRITE) && flags == (MAP_PRIVATE|MAP_ANON));
    ++maps;
    return fail ? MAP_FAILED : mmap(p, len, prot, flags, fd, off);
}
static int release(void *p, size_t len) {
    assert(len == BLOCK_POOL_MEMFD_SIZE && ++unmaps == 1);
    return munmap(p,len);
}
#define mmap reserve
#define munmap release
""" + apple + r"""
static struct anv_state_table table;
static _Atomic int hits;
static _Atomic int seen[8192];
static void *grow(void *arg) {
    uint32_t idx;
    for (int i=0; i<1024; i++) {
        if (anv_state_table_add(&table,&idx,1)) break;
        if (!arg) assert(idx < 8192 && !seen[idx]++);
        assert(table.map[idx].state.idx == idx);
        hits++;
    }
    return NULL;
}
static void race(void *arg) {
    pthread_t threads[8];
    hits=0;
    for(int i=0; i<8; ++i) assert(!pthread_create(&threads[i],NULL,grow,arg));
    for(int i=0; i<8; ++i) assert(!pthread_join(threads[i],NULL));
}
int main(void) {
    alarm(15);
    setenv("NVMTL_SANDBOX_XGDR", "1", 1);
    assert(anv_state_table_init(&table,NULL,UINT32_MAX)==-1 && !maps);
    anv_state_table_finish(&table);
    fail=1;
    assert(anv_state_table_init(&table,NULL,64)==-1 && table.fd==-1 && !table.map);
    anv_state_table_finish(&table);
    anv_state_table_finish(&table);
    assert(!unmaps);
    fail=0;
    assert(!anv_state_table_init(&table,NULL,64) && table.state.end==64);
    struct anv_free_entry *base=table.map;
    race(NULL);
    assert(hits==8192 && table.state.end==8192 && table.map==base);
    uint32_t capacity=BLOCK_POOL_MEMFD_SIZE/ANV_STATE_ENTRY_SIZE, idx=7;
    table.state.next=capacity-3;
    table.state.end=capacity;
    assert(anv_state_table_add(&table,&idx,UINT32_MAX)==-1 && idx==7);
    race(&table);
    assert(hits==3 && table.state.next==capacity && table.map==base);
    assert(anv_state_table_add(&table,&idx,1)==-1 && idx==7);
    anv_state_table_finish(&table);
    anv_state_table_finish(&table);
    assert(unmaps==1 && maps==2 && !table.map && table.fd==-1);
}
""")


def verify_live_capabilities(root, profile):
    """Call the ICD directly. Check the same six queries with and without node access."""
    source = r"""
#include <assert.h>
#include <stdlib.h>
#include <vulkan/vulkan_core.h>
extern PFN_vkVoidFunction vk_icdGetInstanceProcAddr(VkInstance, const char *);
#define LOAD(fn) PFN_vk##fn fn = (PFN_vk##fn)vk_icdGetInstanceProcAddr(inst, "vk" #fn); assert(fn)

int main(int argc, char **argv) {
    int real = argc == 1;
    setenv("NVMTL_SANDBOX_XGDR", "1", 1);
    setenv("MESA_SHADER_CACHE_DISABLE", "true", 1);
    VkInstance inst = VK_NULL_HANDLE;
    LOAD(CreateInstance);
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_2 };
    VkInstanceCreateInfo ci = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    assert(CreateInstance(&ci, NULL, &inst) == VK_SUCCESS);
    LOAD(DestroyInstance);
    LOAD(EnumeratePhysicalDevices);
    LOAD(GetPhysicalDeviceExternalBufferProperties);
    LOAD(GetPhysicalDeviceExternalSemaphoreProperties);
    LOAD(GetPhysicalDeviceExternalFenceProperties);
    LOAD(GetPhysicalDeviceImageFormatProperties2);
    uint32_t count = 1;
    VkPhysicalDevice gpu;
    assert(EnumeratePhysicalDevices(inst, &count, &gpu) == VK_SUCCESS && count == 1);
    for (int i = 0; i < 2; i++) {
        VkPhysicalDeviceExternalBufferInfo bi = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_BUFFER_INFO,
            .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT,
            .handleType = i ? VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT :
                              VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT };
        VkExternalBufferProperties bp = {
            .sType = VK_STRUCTURE_TYPE_EXTERNAL_BUFFER_PROPERTIES,
            .externalMemoryProperties.externalMemoryFeatures = ~0u };
        GetPhysicalDeviceExternalBufferProperties(gpu, &bi, &bp);
        assert(!!bp.externalMemoryProperties.externalMemoryFeatures == real);
        assert(real || !bp.externalMemoryProperties.exportFromImportedHandleTypes);
        VkPhysicalDeviceExternalSemaphoreInfo si = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_SEMAPHORE_INFO,
            .handleType = i ? VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT :
                              VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_OPAQUE_FD_BIT };
        VkExternalSemaphoreProperties sp = {
            .sType = VK_STRUCTURE_TYPE_EXTERNAL_SEMAPHORE_PROPERTIES, .externalSemaphoreFeatures = ~0u };
        GetPhysicalDeviceExternalSemaphoreProperties(gpu, &si, &sp);
        assert(!!sp.externalSemaphoreFeatures == real);
        assert(real || !(sp.compatibleHandleTypes | sp.exportFromImportedHandleTypes));
        VkPhysicalDeviceExternalFenceInfo fi = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_FENCE_INFO,
            .handleType = i ? VK_EXTERNAL_FENCE_HANDLE_TYPE_SYNC_FD_BIT :
                              VK_EXTERNAL_FENCE_HANDLE_TYPE_OPAQUE_FD_BIT };
        VkExternalFenceProperties fp = {
            .sType = VK_STRUCTURE_TYPE_EXTERNAL_FENCE_PROPERTIES, .externalFenceFeatures = ~0u };
        GetPhysicalDeviceExternalFenceProperties(gpu, &fi, &fp);
        assert(!!fp.externalFenceFeatures == real);
        assert(real || !(fp.compatibleHandleTypes | fp.exportFromImportedHandleTypes));
        VkPhysicalDeviceExternalImageFormatInfo ext = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO,
            .handleType = bi.handleType };
        VkPhysicalDeviceImageFormatInfo2 image = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, .pNext = &ext,
            .format = VK_FORMAT_R8G8B8A8_UNORM, .type = VK_IMAGE_TYPE_2D,
            .tiling = VK_IMAGE_TILING_LINEAR, .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT };
        VkImageFormatProperties2 properties = { .sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2 };
        assert(GetPhysicalDeviceImageFormatProperties2(gpu, &image, &properties) ==
               (real ? VK_SUCCESS : VK_ERROR_FORMAT_NOT_SUPPORTED));
    }
    DestroyInstance(inst, NULL);
}
"""
    icd = root / "libvulkan_intel.dylib"
    icd.write_bytes((mesa.WORK / "mesa-anv-flmh-zero-weak" / icd.name).read_bytes())
    subprocess.run(["clang", "-I", mesa.MESA_DIR / "include", "-x", "c", "-", "-x", "none",
                    icd, "-o", root / "caps"], input=source, text=True, check=True)
    subprocess.run([root / "caps"], check=True, timeout=30)
    subprocess.run(["sandbox-exec", "-p", profile, root / "caps", "virtual"], check=True, timeout=30)
    print("PASS: live Vulkan external buffer, semaphore, fence and image fd queries (real/virtual)")


def verify_live_xgdr():
    """Opt in only on the target with the XGDR user client."""
    import tempfile
    source = r"""
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <dirent.h>
#include <sys/stat.h>
#include <xf86drm.h>
#include <xf86drm_xegfx.h>
static void check_enumeration(void) {
    const char *path = "/dev/dri/renderD128";
    DIR *dir = opendir("/dev/dri");
    struct stat st;
    assert(dir && !closedir(dir) && !stat(path, &st) && S_ISCHR(st.st_mode));
    assert(open(path, O_RDWR) == -1 && errno == EPERM);
    assert(open(path, O_RDONLY) == -1 && errno == EPERM);
    for (int i = 0; i < 64; i++) {
        drmDevicePtr dev = NULL;
        assert(drmGetDevices2(0, &dev, 1) == 1);
        assert(dev->bustype == DRM_BUS_PCI && dev->deviceinfo.pci->vendor_id == 0x8086);
        assert(dev->nodes[DRM_NODE_RENDER] && !strcmp(dev->nodes[DRM_NODE_RENDER], path));
        drmFreeDevice(&dev);
    }
    /* Even a single leaked slot would prevent the last open. */
    int slots[32];
    for (int i = 0; i < 32; i++) {
        slots[i] = drmXeGfxOpen(path, O_RDWR);
        assert(drmXeGfxIsVirtualHandle(slots[i]));
    }
    for (int i = 0; i < 32; i++) assert(!drmXeGfxClose(slots[i]));
}

int main(int argc, char **argv) {
    setenv("NVMTL_SANDBOX_XGDR", "1", 1);
    if (argc == 2) {
        check_enumeration();
        return 0;
    }
    int pipes[2];
    assert(pipe(pipes) < 0 && errno == EPERM);
    drmDevicePtr dev = NULL;
    assert(drmGetDevices2(0, &dev, 1) == 1);
    assert(dev->bustype == DRM_BUS_PCI && dev->deviceinfo.pci->vendor_id == 0x8086);
    int fd = drmXeGfxOpen(dev->nodes[DRM_NODE_RENDER], O_RDWR | O_CLOEXEC);
    drmFreeDevice(&dev);
    assert(drmXeGfxIsVirtualHandle(fd) && drmXeGfxVirtualMinor(fd) >= 0);
    assert(!drmGetDevice2(fd, 0, &dev));
    char *name = drmGetDeviceNameFromFd2(fd);
    assert(name && !strcmp(name, dev->nodes[DRM_NODE_RENDER]));
    int peer = drmXeGfxOpen(name, O_RDWR);
    free(name);
    drmFreeDevice(&dev);
    assert(drmXeGfxIsVirtualHandle(peer) && !drmXeGfxSameDevice(peer, fd));
    assert(!drmClose(peer));
    int copy = drmXeGfxDup(fd);
    assert(drmXeGfxSameDevice(copy, fd) && !drmClose(fd));
    uint32_t sync, imported = 0;
    assert(!drmSyncobjCreate(copy, 0, &sync));
    assert(!drmSyncobjSignal(copy, &sync, 1));
    assert(!drmSyncobjWait(copy, &sync, 1, 0, 0, NULL));
    int out = -1;
    assert(drmSyncobjHandleToFD(copy, sync, &out) == -1 && errno == EOPNOTSUPP);
    assert(drmSyncobjExportSyncFile(copy, sync, &out) == -1 && errno == EOPNOTSUPP);
    assert(drmSyncobjImportSyncFile(copy, sync, 0) == -1 && errno == EOPNOTSUPP);
    assert(drmSyncobjFDToHandle(copy, 0, &imported) == -1 && errno == EOPNOTSUPP);
    assert(drmPrimeFDToHandle(copy, 0, &imported) == -1 && errno == EOPNOTSUPP);
    assert(drmPrimeHandleToFD(copy, 0, 0, &out) == -1 && errno == EOPNOTSUPP);
    assert(out == -1 && !drmSyncobjDestroy(copy, sync));
    assert(!drmXeGfxClose(copy));
    assert(drmGetDevice2(copy, 0, &dev) == -EBADF);
    assert(!drmGetDeviceNameFromFd2(copy) && errno == EBADF);
    assert(drmXeGfxDup(copy) == -1 && errno == EBADF);
    assert(drmClose(copy) == -1 && errno == EBADF);
    return 0;
}
"""
    profile = """(version 1)(allow default)(deny file-write*)(deny ipc-posix-shm*)
        (deny file-read* (subpath "/dev/dri"))(deny syscall-unix (syscall-number SYS_pipe))"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        lib = root / "libdrm.2.dylib"
        lib.write_bytes((drm.WORK / "libdrm-flmh-xgdr" / lib.name).read_bytes())
        inc = drm.PREFIX / "include"
        subprocess.run(["clang", "-I", inc, "-I", inc / "libdrm", "-x", "c", "-", "-x", "none",
                        lib, "-o", root / "live"], input=source, text=True, check=True)
        subprocess.run(["sandbox-exec", "-p", profile, root / "live"], check=True, timeout=15)
        readable = profile.replace('file-read* (subpath "/dev/dri")',
                                   'file-read-data (literal "/dev/dri/renderD128") (literal "/dev/dri/card0")')
        subprocess.run(["sandbox-exec", "-p", readable, root / "live", "enumerate"],
                       check=True, timeout=30)
        print("PASS: 64 live PCI enumerations with denied node opens and all 32 slots free")
        verify_live_capabilities(root, profile)


def verify_artifacts():
    def exports(path):
        return set(subprocess.check_output(["xcrun", "nm", "-gjU", path], text=True).splitlines())
    def check(lib, report, required):
        data = json.loads((mesa.DIST / report).read_text())
        assert hashlib.sha256(lib.read_bytes()).hexdigest() == data["binary_sha256"]
        assert set(required) <= exports(lib)
        return data
    lib = drm.WORK / "libdrm-flmh-xgdr/libdrm.2.dylib"
    icd = mesa.WORK / "mesa-anv-flmh-zero-weak/libvulkan_intel.dylib"
    req = drm.LIBDRM_REQUIRED_EXPORTS | drm.REQUIRED_NEW_EXPORTS
    data = check(lib, "LIBDRM-REPORT.json", req)
    assert data["required_exports_verified"] == len(req) and data["undefined_symbol_count"] > 0
    assert exports(lib) == exports(mesa.TARGET_PREFIX / "lib/libdrm.2.dylib")
    for header in ("xf86drm.h", "xf86drm_xegfx.h", "xf86drmMode.h"):
        assert (drm.PREFIX / "include" / header).read_bytes() == (mesa.TARGET_PREFIX / "include" / header).read_bytes()
    data = check(icd, "MESA-ANV-REPORT.json", mesa.REQUIRED_EXPORTS)
    assert data["libdrm_install_id"] == "@loader_path/libdrm.2.dylib"
    assert data["pass2_flat_weak_imports"] == 0 and data["has_chained_fixups"]
    fix = subprocess.check_output(["dyld_info", "-fixups", icd], text=True)
    assert "<flat-namespace>" not in fix and fix.count("[weak-import]") == data["weak_lines"] <= 16
    assert "LC_DYLD_CHAINED_FIXUPS" in subprocess.check_output(["otool", "-l", icd], text=True)
    api = ctypes.CDLL(str(lib), use_errno=True)
    stale = 0x40000000
    assert api.drmXeGfxIsVirtualHandle(stale) == 1
    for name in ("drmXeGfxClose", "drmXeGfxDup", "drmXeGfxVirtualMinor", "drmClose"):
        assert getattr(api, name)(stale) == -1 and ctypes.get_errno() == errno.EBADF
    assert api.drmIoctl(stale, 0, None) == -1 and ctypes.get_errno() == errno.EBADF
    out = ctypes.c_int(-1)
    assert api.drmSyncobjHandleToFD(stale, 1, ctypes.byref(out)) == -1
    assert ctypes.get_errno() == errno.EOPNOTSUPP and out.value == -1


if __name__ == "__main__":
    run_cases(globals())
    # A clean checkout need not contain built Mach-O images or run on XeGfx.
    live = os.environ.get("FLMH_TEST_XGDR_GPU") == "1"
    if live or "FLMH_GRAPHICS_CACHE" in os.environ or (mesa.DIST / "MESA-ANV-REPORT.json").exists():
        verify_artifacts()
        print("PASS: libdrm exports, headers, ANV fixups and stale handles")
    if live:
        verify_live_xgdr()
        print("PASS: live XGDR discovery, retain, syncobj and unsupported fd paths")
