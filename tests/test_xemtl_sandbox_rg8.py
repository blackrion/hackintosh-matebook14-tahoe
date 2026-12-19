"""Exercise slice 45 with the slice 13 quarantine, bounded reads and RG8 views."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SLICE = "subsystems/display-kms/patches/slices/45-xemtl-sandbox-and-rg8-srgb.patch"
PATCH = (ROOT / SLICE).read_text()
SOURCE = "\n".join(line[1:] for line in PATCH.splitlines()
                   if line.startswith((" ", "+")) and not line.startswith("+++"))


def function(name):
    return re.search(r"^static [^\n]*\b" + name + r"\([^;]*?\) \{.*?^\}",
                     SOURCE, re.M | re.S).group()


def exercise(code, objc=False):
    with tempfile.TemporaryDirectory() as td:
        binary = Path(td) / "check"
        flags = ["-fobjc-arc", "-framework", "Foundation"] if objc else []
        subprocess.run(["cc", "-std=gnu11", "-x", "objective-c" if objc else "c",
                        "-", "-o", binary, *flags], input=code, text=True, check=True)
        subprocess.run([binary], check=True, cwd=td)


class SandboxRG8(unittest.TestCase):
    def test_registered_after_scanout(self):
        entries = json.loads((ROOT / "platform/manifest.json").read_text())["patches"]["kms_plugin"]
        self.assertEqual(entries.count(SLICE), 1)
        self.assertGreater(entries.index(SLICE), entries.index(
            "subsystems/display-kms/patches/slices/41-xemtl-protected-ccs-scanout.patch"))
        self.assertNotIn('setenv("XDG_RUNTIME_DIR"', SOURCE)
        self.assertNotIn("O_TRUNC", SOURCE)
        self.assertIn("if (fcCacheOn && path) nvmtl_fcwarm_kick", SOURCE)
        self.assertIn("if (!g_vkpc.cache || !g_vkpc.changes) return", SOURCE)
        self.assertIn("if (nvmtl_priority_retry(requested, first))", SOURCE)
        self.assertIn("g_dev = pending", SOURCE)
        self.assertIn("if (enabled && !spvData) spvData = nvmtl_spvcache_read(leaf, spvp", SOURCE)
        self.assertIn("if (fcCacheOn) hit = nvmtl_spvcache_read(memoKey, path", SOURCE)

    def test_atomic_stores(self):
        writer = function("nvmtl_cache_write_atomic")
        self.assertIn("O_EXCL | O_NOFOLLOW | O_CLOEXEC", writer)
        self.assertNotIn("fsync", writer)
        self.assertNotIn("O_TRUNC", SOURCE)
        # The translator's scratch input is unrelated to persistent caches.
        self.assertNotIn("writeToFile:", SOURCE.replace("[air writeToFile:inp atomically:NO]", ""))
        for data, path in (("spvData", "spvp"), ("out", "p"), ("[NSData dataWithBytes:&r length:sizeof r]", "rp"),
                           ("d", "path"), ("result", "path"), ("data", "path")):
            self.assertIn(f"nvmtl_cache_write_atomic({data}, {path})", SOURCE)
        for text in ("memoryIR", "ll"):
            self.assertIn(f"nvmtl_cache_write_string_atomic({text}, cache)", SOURCE)
        self.assertIn("return nvmtl_cache_write_atomic(data, path);", function("nvmtl_fcwarm_write_atomic"))

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin sandbox")
    def test_webkit_syscalls(self):
        import platform
        profile = Path("/System/Library/Frameworks/WebKit.framework/Versions/A/Resources/com.apple.WebKit.GPUProcess.sb")
        if int(platform.mac_ver()[0].split(".")[0]) >= 26:
            sb = profile.read_text()
            start = sb.index("(when (defined? 'syscall-unix)")
            block = sb[start:sb.index("\n(when ", start + 1)]
        else:
            # macOS 15 CI has a different WebKit profile.
            block = """(deny syscall-unix)
(allow syscall-unix (syscall-number
    SYS_exit SYS_getuid SYS_geteuid SYS_getgid SYS_issetugid SYS_getpid
    SYS_open SYS_openat SYS_open_nocancel SYS_close SYS_close_nocancel
    SYS_mkdir SYS_mkdirat SYS_faccessat SYS_access SYS_rename SYS_unlink
    SYS_fstat64 SYS_fstatat64 SYS_stat64 SYS_lstat64 SYS_readlink SYS_getattrlist
    SYS_fcntl SYS_fcntl_nocancel SYS_read SYS_read_nocancel SYS_write SYS_write_nocancel
    SYS_mmap SYS_munmap SYS_mprotect SYS_madvise SYS_thread_selfid
    SYS_ulock_wait SYS_ulock_wake SYS_gettimeofday SYS_getentropy))"""
        guard = (ROOT / SLICE).with_name("10-xemtl-vk-pipeline-cache.patch").read_text()
        guard = re.search(r"^\+static BOOL nvmtl_disk_cache_disallowed.*?^\+}", guard, re.M | re.S).group()
        functions = "\n".join(function(n) for n in (
            "nvmtl_is_shared_ro_path", "nvmtl_scoped_cache", "nvmtl_cache_write_atomic",
            "nvmtl_cache_write_string_atomic", "nvmtl_spvcache_file", "nvmtl_cache_valid", "nvmtl_spvcache_read"))
        exercise("""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <sandbox.h>
#include <stdatomic.h>
#include <sys/stat.h>
#include <unistd.h>
#define getprogname() "com.apple.WebKit.GPU"
#define NVMTL_SHARED_RO_ROOT "/shared"
static NSString *nvmtl_shared_root(void) { return @NVMTL_SHARED_RO_ROOT; }
static NSString *nvmtl_shared_ro_sibling(NSString *leaf, NSString *sub) { return nil; }
static _Atomic unsigned long gSpvRoHits;
""" + re.sub(r"^\+", "", guard, flags=re.M) + "\n" + functions + """
int main(void) { @autoreleasepool {
    char cwd[PATH_MAX];
    assert(getcwd(cwd, sizeof cwd));
    NSString *root = @(cwd);
    NSString *c = [root stringByAppendingString:@"/C/com.apple.WebKit.GPU+client"];
    NSString *t = [root stringByAppendingString:@"/T/com.apple.WebKit.GPU+client"];
    assert(!mkdir("C", 0700) && !mkdir("T", 0700));
    assert(!mkdir(c.fileSystemRepresentation, 0700) && !mkdir(t.fileSystemRepresentation, 0700));
    assert(!setenv("TMPDIR", t.fileSystemRepresentation, 1));
    int fd = open("probe", O_WRONLY | O_CREAT | O_EXCL, 0600);
    assert(fd >= 0 && !fsync(fd) && getegid() != (gid_t)-1);
    char *err = NULL;
    if (sandbox_init(""" + json.dumps("(version 1)(allow default)\n" + block) + """, 0, &err)) {
        fprintf(stderr, "%s\\n", err);
        return 1;
    }
    errno = 0;
    assert(getegid() == (gid_t)-1 && errno == EPERM);
    errno = 0;
    assert(fsync(fd) == -1 && errno == EPERM);
    close(fd);
    assert(!nvmtl_disk_cache_disallowed());
    NSString *dir = nvmtl_scoped_cache(@"spvcache");
    assert([dir isEqual:[c stringByAppendingString:@"/xemtl/spvcache"]]);
    NSString *leaf = @"key.fragment.tag.c3.spv", *path = [dir stringByAppendingPathComponent:leaf];
    uint32_t words[] = {0x07230203, 0x10000, 0, 8, 0, (5u<<16)|15, 4, 1, 0x6e69616d, 0, (1u<<16)|56};
    NSData *data = [NSData dataWithBytes:words length:sizeof words];
    assert(nvmtl_cache_write_string_atomic(@"old", path));
    assert(nvmtl_cache_write_atomic(data, path));
    BOOL shared = YES;
    assert([nvmtl_spvcache_read(leaf, path, &shared) isEqual:data] && !shared);
}}
""", objc=True)

    def test_scoped_webkit_cache(self):
        # Public C/T roots have no client suffix. Only TMPDIR supplies it.
        self.assertIn('dir = nvmtl_scoped_cache(@"aircache");', SOURCE)
        self.assertIn('dir = nvmtl_scoped_cache(@"spvcache");', SOURCE)
        exercise("""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#define getprogname() "com.apple.WebKit.GPU"
#define NVMTL_SHARED_RO_ROOT "/Library/GPUBundles/xemtl"
static NSString *shared;
static NSString *nvmtl_shared_root(void) { return shared; }
""" + function("nvmtl_is_shared_ro_path") + "\n" + function("nvmtl_scoped_cache") + """
int main(void) { @autoreleasepool {
    char cwd[PATH_MAX];
    assert(getcwd(cwd, sizeof cwd));
    NSString *root = @(cwd);
    NSString *c = [root stringByAppendingString:@"/C/com.apple.WebKit.GPU+client"];
    NSString *t = [root stringByAppendingString:@"/T/com.apple.WebKit.GPU+client"];
    shared = @NVMTL_SHARED_RO_ROOT;
    assert(!mkdir("C", 0700) && !mkdir("T", 0700));
    assert(!mkdir(c.fileSystemRepresentation, 0700) && !mkdir(t.fileSystemRepresentation, 0700));
    setenv("TMPDIR", [t stringByAppendingString:@"/"].fileSystemRepresentation, 1);
    NSString *spv = [c stringByAppendingString:@"/xemtl/spvcache"];
    NSString *fallback = [t stringByAppendingString:@"/xemtl/spvcache"];
    assert([nvmtl_scoped_cache(@"aircache") isEqual:[c stringByAppendingString:@"/xemtl/aircache"]]);
    assert([nvmtl_scoped_cache(@"spvcache") isEqual:spv]);
    struct stat st;
    assert(!lstat(spv.fileSystemRepresentation, &st) && (st.st_mode & 0777) == 0700);
    assert(access(fallback.fileSystemRepresentation, F_OK) && errno == ENOENT);
    shared = c.stringByResolvingSymlinksInPath;
    assert([nvmtl_scoped_cache(@"spvcache") isEqual:fallback]);
    shared = @NVMTL_SHARED_RO_ROOT;
    assert(!chmod(spv.fileSystemRepresentation, 0770));
    assert([nvmtl_scoped_cache(@"spvcache") isEqual:fallback]);
    assert(!chmod(t.fileSystemRepresentation, 0500));
    assert(!nvmtl_scoped_cache(@"spvcache"));
    assert(!chmod(t.fileSystemRepresentation, 0700));
    assert(!chmod(fallback.fileSystemRepresentation, 0702));
    assert(!nvmtl_scoped_cache(@"spvcache"));
    assert(!chmod(spv.fileSystemRepresentation, 0700));
    NSString *mid = spv.stringByDeletingLastPathComponent;
    assert(!rename(mid.fileSystemRepresentation, "real"));
    assert(!symlink("../../real", mid.fileSystemRepresentation));
    assert(!nvmtl_scoped_cache(@"spvcache"));
    assert(!unlink(mid.fileSystemRepresentation));
    assert(!chmod(c.fileSystemRepresentation, 0770));
    assert(!nvmtl_scoped_cache(@"spvcache"));
    assert(access(mid.fileSystemRepresentation, F_OK) && errno == ENOENT);
    setenv("TMPDIR", "T/com.apple.WebKit.GPU+client", 1);
    assert(!nvmtl_scoped_cache(@"aircache"));
}}
""", objc=True)

    def test_storage_and_external_boundary(self):
        self.assertRegex(SOURCE, r"case MTLPixelFormatRG8Unorm_sRGB:\s+\*vk = VK_FORMAT_R8G8B8A8_SRGB")
        self.assertRegex(SOURCE, r"iosurface:\(IOSurfaceRef\)surf plane:\(NSUInteger\)plane \{\s+"
                                 r"if \(d.pixelFormat == MTLPixelFormatRG8Unorm_sRGB\) return nil")
        self.assertIn("MTLTextureSwizzleZero", SOURCE)
        self.assertIn("MTLTextureSwizzleOne", SOURCE)
        self.assertEqual(SOURCE.count("? nvmtl_rg_buffer_copy("), 2)
        self.assertIn("nvmtl_vk_cmd_generate_range(&c, im", SOURCE)

    def test_mip_lost_witness_quarantines_image_and_command(self):
        self.assertRegex(SOURCE, r"if \(nvmtl_rg_mip_submit\(t->_q, im\) == -2\)\s+"
                                 r"\(void\)CFBridgingRetain\(r\)")
        # Compile the actual reservation, cleanup, barrier and quarantine from slice 13.
        lifetime = (ROOT / SLICE).with_name("13-xemtl-surface-lifetime.patch").read_text()
        code = "\n".join(line[1:] for line in lifetime.splitlines() if line.startswith((" ", "+")))
        lifecycle = code[code.index("typedef struct nvmtl_asyncup {"):code.index("static int nvmtl_asyncup_begin(")]
        exercise("""
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef int nvk_queue, nvmtl_inflight;
typedef struct { int id; } nvk_cmdbuf;
typedef struct { size_t alloc, size; void *buf; } nvk_buffer;
typedef struct { uint64_t up_token, alloc; unsigned mips; } nvk_image;
static _Atomic uint64_t g_wit_quarantined_bytes;
#define nvlog(...) ((void)0)
static int nvmtl_vk_submit_finish(nvmtl_inflight *i) { abort(); }
static void nvmtl_vk_buffer_destroy(nvk_buffer *b) { abort(); }
static int submits, result, recording, abandoned;
static int nvmtl_vk_cmd_begin(nvk_queue *q, nvk_cmdbuf *c) { c->id = 17; return 0; }
static void nvmtl_vk_cmd_abandon(nvk_cmdbuf *c) { ++abandoned; }
static int nvmtl_vk_submit_wait(nvk_cmdbuf *c) { ++submits; return result; }
""" + lifecycle + """
static int nvmtl_vk_cmd_generate_range(nvk_cmdbuf *c, nvk_image *im, int a, int n, int b, int d, int e) {
    assert(im->up_token == NVMTL_UP_BUSY && n == 3);
    return recording;
}
""" + function("nvmtl_rg_mip_submit") + """
int main(void) {
    nvk_image im = {.alloc = 4096, .mips = 3};
    recording = -1;
    assert(nvmtl_rg_mip_submit(NULL, &im) == -1 && !im.up_token && abandoned == 1 && !submits);
    recording = 0;
    for (result = 0; result >= -1; --result)
        assert(nvmtl_rg_mip_submit(NULL, &im) == result && !im.up_token && !g_failed_uploads);
    result = -2;
    assert(nvmtl_rg_mip_submit(NULL, &im) == -2 && im.up_token == NVMTL_UP_LOST);
    assert(g_failed_uploads && g_failed_uploads->cb.id == 17 && !g_failed_uploads->stage.buf);
    assert(g_failed_uploads->retained.up_token == NVMTL_UP_LOST && g_wit_quarantined_bytes == 4096);
    assert(nvmtl_vk_image_upload_barrier(&im) == -2);
    assert(nvmtl_rg_mip_submit(NULL, &im) == -2 && submits == 3 && abandoned == 1);
    assert(im.up_token == NVMTL_UP_LOST && !g_failed_uploads->next);
}
""")

    def test_same_format_views_and_swizzle(self):
        self.assertEqual(SOURCE.count("if (!nvmtl_rg_view_compatible(_fmt, f)) return nil"), 2)
        self.assertEqual(SOURCE.count("!nvmtl_rg_sample_view(v, v.swizzle)"), 2)
        self.assertIn("return nvmtl_rg_sample_view(v, sw) ? v : nil", SOURCE)
        view = function("nvmtl_rg_sample_view")
        self.assertIn("[v nvi], VK_FORMAT_R8G8B8A8_SRGB", view)
        self.assertIn("v->_baseLevel, v->_mips, v->_baseSlice, v->_viewSlices", view)
        self.assertIn("v->_swzView = sample", view)
        self.assertNotIn("_ownView", view)
        exercise("""
#include <assert.h>
typedef int BOOL, MTLPixelFormat;
enum { MTLPixelFormatRG8Unorm_sRGB = 31 };
typedef enum { MTLTextureSwizzleZero, MTLTextureSwizzleOne, R, G,
               MTLTextureSwizzleBlue, MTLTextureSwizzleAlpha } MTLTextureSwizzle;
typedef struct { MTLTextureSwizzle red, green, blue, alpha; } MTLTextureSwizzleChannels;
""" + function("nvmtl_rg_view_compatible") + "\n" + function("nvmtl_rg_swizzle") + """
int main(void) {
    for (int f = 0; f <= 255; ++f) {
        assert(nvmtl_rg_view_compatible(31, f) == (f == 31));
        assert(nvmtl_rg_view_compatible(f, 31) == (f == 31));
    }
    MTLTextureSwizzleChannels sw = {G, R, MTLTextureSwizzleBlue, MTLTextureSwizzleAlpha};
    sw = nvmtl_rg_swizzle(nvmtl_rg_swizzle(sw)); // snapshot reapplies the composed mapping
    assert(sw.red == G && sw.green == R && sw.blue == MTLTextureSwizzleZero && sw.alpha == MTLTextureSwizzleOne);
    sw = nvmtl_rg_swizzle((MTLTextureSwizzleChannels){MTLTextureSwizzleAlpha, MTLTextureSwizzleBlue, G, R});
    assert(sw.red == MTLTextureSwizzleOne && sw.green == MTLTextureSwizzleZero && sw.blue == G && sw.alpha == R);
}
""")

    def test_row_bounds_before_transfer(self):
        for ptr in ("src", "dst"):
            self.assertIn(f"if (!nvmtl_row_layout({ptr}, row_bytes, cols, rows, bpp, img->rg_srgb", SOURCE)
        exercise("""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
""" + function("nvmtl_row_layout") + """
int main(void) {
    size_t pitch, bytes;
    char buf[18];
    assert(nvmtl_row_layout(buf, 9, 3, 2, 4, true, &pitch, &bytes) && pitch == 12 && bytes == 24);
    assert(!nvmtl_row_layout(buf, 5, 3, 2, 4, true, &pitch, &bytes));
    assert(!nvmtl_row_layout(buf, SIZE_MAX/2 + 1, 3, 3, 4, true, &pitch, &bytes));
    assert(!nvmtl_row_layout(buf, SIZE_MAX - 1, 3, 2, 4, true, &pitch, &bytes));
    assert(!nvmtl_row_layout(buf, SIZE_MAX, SIZE_MAX/2 + 1, 1, 4, true, &pitch, &bytes));
    assert(!nvmtl_row_layout((void *)1, 2, 1, SIZE_MAX/4 + 1, 4, true, &pitch, &bytes));
    assert(!nvmtl_row_layout((void *)(UINTPTR_MAX - 1), 6, 3, 1, 4, true, &pitch, &bytes));
}
""")

    def test_row_stride_and_priority(self):
        exercise("""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef enum { VK_SUCCESS, VK_ERROR_INITIALIZATION_FAILED, VK_ERROR_NOT_PERMITTED_KHR,
               VK_ERROR_DEVICE_LOST, VK_ERROR_OUT_OF_DEVICE_MEMORY } VkResult;
""" + "\n".join(map(function, ["nvmtl_rg_expand", "nvmtl_rg_pack", "nvmtl_priority_retry"])) + """
int main(void) {
    for (int err = VK_SUCCESS; err <= VK_ERROR_OUT_OF_DEVICE_MEMORY; ++err) {
        assert(!nvmtl_priority_retry(false, err));
        assert(nvmtl_priority_retry(true, err) == (err == VK_ERROR_INITIALIZATION_FAILED ||
                                                    err == VK_ERROR_NOT_PERMITTED_KHR));
    }
    uint8_t raw[3][521], expanded[3][1031], result[3][521];
    memset(raw, 0xa5, sizeof raw);
    memset(expanded, 0xcd, sizeof expanded);
    memset(result, 0xa5, sizeof result);
    for (int y = 0; y < 3; ++y) {
        for (int x = 0; x < 514; ++x) raw[y][x] = (uint8_t)(x + 31*y);
        nvmtl_rg_expand(expanded[y], raw[y], 257);
        for (int x = 0; x < 257; ++x) {
            assert(expanded[y][4*x] == raw[y][2*x] && expanded[y][4*x+1] == raw[y][2*x+1]);
            assert(!expanded[y][4*x+2] && expanded[y][4*x+3] == 255);
        }
        assert(expanded[y][1028] == 0xcd);
        nvmtl_rg_pack(result[y], expanded[y], 257);
    }
    assert(!memcmp(raw, result, sizeof raw));
}
""")

    @unittest.skipUnless(sys.platform == "darwin", "requires Foundation")
    def test_memo_promotes_recent_shader(self):
        memo = SOURCE[SOURCE.index("@interface XeMTLShaderMemo"):SOURCE.index("static XeMTLShaderMemo *nvmtl_memo")]
        exercise("""
#import <Foundation/Foundation.h>
#include <assert.h>
""" + memo + """
int main(void) { @autoreleasepool {
    XeMTLShaderMemo *cache = [XeMTLShaderMemo new];
    NSData *value = [@"value" dataUsingEncoding:NSUTF8StringEncoding];
    for (int i = 0; i < 256; ++i)
        [cache setObject:value forKey:@(i).stringValue cost:value.length];
    assert([cache objectForKey:@"0"]);
    [cache setObject:value forKey:@"256" cost:value.length];
    assert(![cache objectForKey:@"1"]);
    assert([cache objectForKey:@"0"] && [cache objectForKey:@"256"]);
    [cache setObject:value forKey:@"0" cost:value.length];
    assert([cache objectForKey:@"2"]);
} }
""", objc=True)

    @unittest.skipUnless(sys.platform == "darwin", "requires Foundation")
    def test_readonly_without_rw_and_corruption(self):
        reader = function("nvmtl_spvcache_file")
        self.assertIn("O_RDONLY | O_NOFOLLOW | O_CLOEXEC", reader)
        self.assertIn("fstat(fd, &st)", reader)
        self.assertNotIn("dataWithContentsOfFile", reader + function("nvmtl_spvcache_read"))
        exercise("""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdatomic.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <errno.h>
#include <unistd.h>
static _Atomic unsigned long gSpvRoHits;
static NSString *nvmtl_shared_ro_sibling(NSString *leaf, NSString *sub) {
    return [sub stringByAppendingPathComponent:leaf];
}
// Switch the pathname after fstat, force an interrupt, then short reads.
static int race, reads;
static ssize_t interrupted_read(int fd, void *buf, size_t n) {
    if (!race) return read(fd, buf, n);
    if (race == 2) return 0;
    if (!reads++) {
        assert(!rename("replacement", "spvcache/key.fragment.tag.c3.spv"));
        errno = EINTR;
        return -1;
    }
    return read(fd, buf, n > 7 ? 7 : n);
}
#define read interrupted_read
""" + reader + """
#undef read
""" + function("nvmtl_cache_valid") + "\n" + function("nvmtl_spvcache_read") + """
int main(void) { @autoreleasepool {
    assert(!mkdir("spvcache", 0700));
    NSString *leaf = @"key.fragment.tag.c3.spv", *ro = [@"spvcache" stringByAppendingPathComponent:leaf];
    uint32_t words[] = {0x07230203, 0x10000, 0, 8, 0, (5u<<16)|15, 4, 1, 0x6e69616d, 0, (1u<<16)|56};
    NSData *good = [NSData dataWithBytes:words length:sizeof words];
    NSData *bad = [good subdataWithRange:NSMakeRange(0, sizeof words - 4)];
    BOOL shared = NO;
    assert([good writeToFile:ro atomically:YES]);
    assert([nvmtl_spvcache_read(leaf, nil, &shared) isEqual:good] && shared);
    assert([bad writeToFile:@"rw" atomically:YES]);
    assert([nvmtl_spvcache_read(leaf, @"rw", &shared) isEqual:good] && shared);
    assert([good writeToFile:@"rw" atomically:YES]);
    assert([nvmtl_spvcache_read(leaf, @"rw", &shared) isEqual:good] && !shared);
    assert([bad writeToFile:ro atomically:YES]);
    assert(!nvmtl_spvcache_read(leaf, nil, &shared) && !shared);
    assert([[NSData dataWithContentsOfFile:ro] isEqual:bad] && gSpvRoHits == 2);
    assert(!nvmtl_spvcache_read(@"../rw", nil, NULL));
    const char *name = ro.fileSystemRepresentation;
    assert([good writeToFile:ro atomically:YES] && [bad writeToFile:@"replacement" atomically:YES]);
    race = 1;
    assert([nvmtl_spvcache_read(leaf, nil, &shared) isEqual:good] && shared && reads > 2);
    race = 0;
    assert(!nvmtl_spvcache_read(leaf, nil, &shared) && !shared);
    assert([good writeToFile:ro atomically:YES]);
    race = 2;
    assert(!nvmtl_spvcache_read(leaf, nil, &shared));
    race = 0;
    assert(!chmod(name, 0666) && !nvmtl_spvcache_read(leaf, nil, &shared));
    assert(!chmod(name, 0600) && !truncate(name, (96u << 20) + 1));
    assert(!nvmtl_spvcache_file(ro, YES));
    assert(!unlink(name) && !symlink("../rw", name) && !nvmtl_spvcache_read(leaf, nil, &shared));
    assert(!unlink(name) && !mkdir(name, 0700) && !nvmtl_spvcache_file(ro, YES));
} }
""", objc=True)


if __name__ == "__main__":
    unittest.main()
