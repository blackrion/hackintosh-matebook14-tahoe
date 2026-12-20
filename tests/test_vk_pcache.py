#!/usr/bin/env python3
"""Offline slice 10 contracts. Exercise the patched C decisions without a device or a cache."""
from __future__ import annotations

import json
import re
import subprocess
import unittest
from _paths import REPO, ordered

from _native import run_native, headers, WARN

PATCH = "subsystems/display-kms/patches/slices/10-xemtl-vk-pipeline-cache.patch"
FLAGS = ["-std=c11", *WARN]

def source(section: str, markers: str = " +") -> str:
    """Keep hunk code only, excluding diff headers, function labels and comments."""
    hunks = re.split(r"^@@ .*?@@.*\n", section, flags=re.M)[1:]
    lines = [line[1:] for h in hunks for line in h.splitlines() if line and line[0] in markers]
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", "\n".join(lines), flags=re.S)

def function(code: str, name: str) -> str:
    match = re.search(rf"^static [^;\n]*\b{name}\([^;{{]*\)\s*\{{.*?^\}}", code, re.M | re.S)
    if not match:
        raise AssertionError(f"missing definition: {name}")
    return match[0]

class PipelineCache(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (REPO / PATCH).read_text(encoding="utf-8")
        sections = re.split(r"^diff --git a/plugin/(\S+) b/plugin/\1\n", patch, flags=re.M)
        cls.files = dict(zip(sections[1::2], sections[2::2]))
        cls.header = source(cls.files["flmh_board_vkcache.h"])
        cls.library = source(cls.files["NVMTLLibraryLoad.m"])
        cls.vk = source(cls.files["nvmtl_vk.c"])

    def test_checkpoint_skips_identical_export_and_retries_race(self):
        h = self.header
        src = r"""
#define _DARWIN_C_SOURCE
""" + headers("assert.h errno.h fcntl.h stddef.h stdint.h stdbool.h stdatomic.h stdio.h"
              " stdlib.h string.h sys/stat.h sys/param.h unistd.h dispatch/dispatch.h Block.h") + r"""
#define VK_UUID_SIZE 16
typedef int VkResult, VkPipelineCache; typedef uint8_t VkPipelineCacheHeaderVersionOne[32];
typedef VkResult (*PFN_vkGetPipelineCacheData)(int, int, size_t *, void *); enum { VK_SUCCESS, VK_INCOMPLETE };
static _Atomic int g_state = 1; static int g_dev;
static void nvlog(const char *fmt, ...) { (void)fmt; }
static uint64_t now = 100, due; static dispatch_block_t retry;
static uint64_t pc_now(void) { return now; }
static void enqueue(uint64_t delay, dispatch_block_t block) {
    assert(!retry && delay); due = now + delay; retry = dispatch_block_create(0, block);
}
#define dispatch_time(base, delay) (delay)
#define dispatch_after(when, queue, block) enqueue(when, block)
""" + h[h.index("#include"):h.index("static inline uint64_t pc_now")] + function(h, "pc_io") + h[
            h.index("typedef enum {", h.index("static bool pc_io")):h.index("static void pc_checkpoint(void)\n{")
        ] + function(h, "pc_checkpoint") + r"""
#undef dispatch_time
#undef dispatch_after
static void run_retry(unsigned seconds) {
    assert(retry && g_vkpc.pending && due == now + seconds*g_vkpc.retry_unit); dispatch_block_t block = retry;
    retry = NULL; now = due; block();
    Block_release(block);
}
static int exports, races; static unsigned char content = 1;
static VkResult snapshot(int dev, int cache, size_t *n, void *out) {
    assert(dev == g_dev && cache == 42);
    if (out) {
        assert(*n >= 64); memset(out, content, 64); ++exports;
        if (races) { --races; ++content; ++g_vkpc.generation; }
    }
    *n = 64; return VK_SUCCESS;
}
int main(void) {
    g_vkpc.data = snapshot; g_vkpc.cache = 42; g_vkpc.limit = 1024;
    char dir[] = "/tmp/flmh-vkpc.XXXXXX"; assert(mkdtemp(dir)); g_vkpc.dir = open(dir, O_RDONLY | O_DIRECTORY);
    assert(g_vkpc.dir >= 0); struct stat first, second, changed; g_vkpc.generation = 1;
    pc_checkpoint(); assert(exports == 1 && g_vkpc.handled == 1);
    int old = openat(g_vkpc.dir, PC_FILE, O_RDONLY); assert(old >= 0 && !fstat(old, &first));
    ++g_vkpc.generation; pc_checkpoint(); assert(exports == 2 && g_vkpc.handled == 2);
    assert(!fstatat(g_vkpc.dir, PC_FILE, &second, 0));
    assert(first.st_ino == second.st_ino &&
           first.st_mtimespec.tv_sec == second.st_mtimespec.tv_sec &&
           first.st_mtimespec.tv_nsec == second.st_mtimespec.tv_nsec);
    pc_checkpoint(); assert(exports == 2); ++g_vkpc.generation;
    races = 1; pc_checkpoint(); assert(exports == 4 && g_vkpc.handled == 4);
    int fd = openat(g_vkpc.dir, PC_FILE, O_RDONLY);
    assert(fd >= 0 && !fstat(fd, &changed) && changed.st_ino != first.st_ino); unsigned char bytes[64];
    assert(pread(fd, bytes, 64, sizeof(pc_header)) == 64);
    for (int i = 0; i < 64; ++i) assert(bytes[i] == 2);
    ++g_vkpc.generation; races = 2; pc_checkpoint();
    assert(exports == 6 && g_vkpc.handled == 6 && g_vkpc.generation == 7); pc_checkpoint();
    assert(exports == 7 && g_vkpc.handled == 7);
    // Keep PC_TMP occupied by a directory so even a privileged test gets a
    // real openat/unlinkat failure. A pending timer must coalesce new work.
    g_vkpc.retry_unit = NSEC_PER_MSEC; assert(!mkdirat(g_vkpc.dir, PC_TMP, 0700)); ++content;
    ++g_vkpc.generation; pc_checkpoint(); assert(exports == 8 && g_vkpc.failures == 1 && !g_vkpc.saved_length);
    assert(g_vkpc.handled == 7 && !fstatat(g_vkpc.dir, PC_FILE, &second, 0)); ++g_vkpc.generation;
    pc_checkpoint(); assert(exports == 8 && g_vkpc.pending); const unsigned delays[] = {5, 15, 30, 30, 30, 300};
    for (unsigned i = 0; i < 6; ++i) {
        run_retry(delays[i]); assert(exports == 9+(int)i && g_vkpc.handled == 7 && !g_vkpc.saved_length);
        assert(g_vkpc.failures == (i < 4 ? i+2 : 5));
    }
    assert(!unlinkat(g_vkpc.dir, PC_TMP, AT_REMOVEDIR)); run_retry(300);
    assert(exports == 15 && g_vkpc.handled == 9 && g_vkpc.saved_length == 64);
    assert(!g_vkpc.pending && !retry && !g_vkpc.failures);
    assert(!fstatat(g_vkpc.dir, PC_FILE, &changed, 0) && changed.st_ino != second.st_ino);
    // Oversize removes both names. Returning to identical bytes must republish.
    assert(!linkat(g_vkpc.dir, PC_FILE, g_vkpc.dir, PC_USED, 0)); g_vkpc.limit = 63; ++g_vkpc.generation;
    pc_checkpoint(); assert(exports == 15 && g_vkpc.handled == 10 && !g_vkpc.saved_length && !retry);
    assert(fstatat(g_vkpc.dir, PC_FILE, &changed, 0) == -1 && errno == ENOENT);
    assert(fstatat(g_vkpc.dir, PC_USED, &changed, 0) == -1 && errno == ENOENT); g_vkpc.limit = 64;
    ++g_vkpc.generation; pc_checkpoint();
    assert(exports == 16 && g_vkpc.handled == 11 && g_vkpc.saved_length == 64);
    int restored = openat(g_vkpc.dir, PC_FILE, O_RDONLY);
    assert(restored >= 0 && pread(restored, bytes, 64, sizeof(pc_header)) == 64);
    for (int i = 0; i < 64; ++i) assert(bytes[i] == content);
    close(restored); close(old); close(fd);
    assert(!unlinkat(g_vkpc.dir, PC_FILE, 0)); close(g_vkpc.dir); assert(!rmdir(dir));
}
"""
        run_native("vkpc_checkpoint", src, "c", FLAGS + ["-fblocks"])

    def test_manifest_and_patch(self):
        groups = json.loads((REPO / "platform/manifest.json").read_text())["patches"]
        # Slice 10 closes the production cache baseline, before subsequent plugin fixes.
        self.assertEqual(groups["kms_plugin"][-34:], [PATCH] + [
            "subsystems/display-kms/patches/slices/" + name for name in (
                "11-xemtl-static-samplers.patch", "12-xemtl-submit-tickets.patch",
                "13-xemtl-surface-lifetime.patch", "17-xemtl-snow-empty-asm.patch",
                "18-xemtl-selfsnap-opt.patch", "19-xemtl-stencil-emu-detect.patch",
                "20-xemtl-split-depth-stencil.patch", "21-xemtl-blit-subresources.patch",
                "22-xemtl-fc-coalescing.patch", "23-xemtl-binary-archive.patch",
                "24-xemtl-mixed-hold-release.patch", "26-xemtl-vk-conformance.patch",
                "27-xemtl-drawable-blit-refl.patch", "29-xemtl-unbind-lod-resolve.patch",
                "30-xemtl-heap-depth-cmdbuf-desc.patch", "31-xemtl-3d-attachment-view.patch",
                "33-xemtl-multiqueue-fence-retire.patch", "34-xemtl-ahead-fallback-nonblocking.patch",
                "35-xemtl-iosurface-intra-encoder-selfsnap.patch", "36-xemtl-pass-sample-final-layout.patch",
                "38-xemtl-qos-priority-and-ws-telemetry.patch", "39-xemtl-attachment-feedback-loop.patch",
                "40-xemtl-scheduled-after-submit.patch", "41-xemtl-protected-ccs-scanout.patch",
                "45-xemtl-sandbox-and-rg8-srgb.patch",
                "46-xemtl-lazy-device-and-reclaim.patch",
                "47-iosurface-app-write-sync.patch",
                "48-xemtl-mps-correctness-and-qos.patch",
                "50-xemtl-async-library-and-functions.patch",
                "51-xemtl-adaptive-descriptor-batches.patch",
                "52-xemtl-compact-first-allocations.patch",
                "53-xemtl-partial-clear-and-witness.patch",
                "55-xemtl-gpu-metadata.patch")])
        self.assertEqual(sum(paths.count(PATCH) for paths in groups.values()), 1)
        stats = subprocess.check_output(["git", "apply", "--numstat", "--", PATCH], cwd=REPO, text=True)
        names = ["NVMTLLibraryLoad.m", "XeMTLDevice.m", "flmh_board_vkcache.h", "nvmtl_vk.c"]
        self.assertCountEqual([s.split("\t")[-1] for s in stats.splitlines()], ["plugin/" + n for n in names])
        self.assertEqual(set(self.files), set(names))
        self.assertIn("--- /dev/null\n+++ b/plugin/flmh_board_vkcache.h", self.files["flmh_board_vkcache.h"])

    def test_identity_and_production_clock(self):
        for name, section in self.files.items():
            self.assertNotRegex(source(section, "+"),
                                r"(?i)\bnp_\w+|nvmtl_stall_probe|xemtl_\w*probe|/tmp/", name)
        self.assertIn("clock_gettime_nsec_np(CLOCK_UPTIME_RAW)", self.header)
        self.assertRegex(self.header, r"_Static_assert\(\s*sizeof\(pc_header\)\s*==\s*144\b")
        init = function(self.header, "pc_init")
        self.assertIn('const char *debug = getenv("INTEL_DEBUG") ?: "";', init)
        # Compile the real disk layout and the length gate, with only the SDK constants supplied.
        layout = self.header[self.header.index("typedef struct {"):self.header.index("static struct {")]
        gate = init[init.index("size_t debug_len"):init.index("if (!pc_uuid(")]
        digest = init.index("CC_SHA256(debug, (CC_LONG)debug_len, g_vkpc.identity.debug)")
        self.assertLess(digest, init.index("pc_directory(test)"))
        src = r"""
#define _POSIX_C_SOURCE 200809L
""" + headers("assert.h stddef.h stdint.h string.h") + r"""
enum { VK_UUID_SIZE = 16, CC_SHA256_DIGEST_LENGTH = 32 };
""" + layout + r"""
static int debug_size(const char *debug) {
""" + gate + r"""
    return (int)debug_len;
disabled:
    return -1;
}
int main(void) {
    assert(sizeof(pc_header) == 144); char value[65538]; memset(value, 'a', sizeof value);
    value[65537] = 0; assert(debug_size(value) == -1); assert(debug_size(value + 1) == 65536);
    assert(debug_size("") == 0);
}
"""
        run_native("vkpc_identity", src, "c", FLAGS)

    def test_crash_marker_and_oversize(self):
        # Run the real pre-open logic and oversize branch with deterministic syscall failures.
        load = function(self.header, "pc_load").split("{", 1)[1]
        save = function(self.header, "pc_save")
        before_open = load[:load.index("int fd = openat(")]
        oversize = save[save.index("if (n > g_vkpc.limit)"):save.index("size_t capacity")]
        src = r"""
#define _POSIX_C_SOURCE 200809L
""" + headers("assert.h errno.h fcntl.h stdbool.h stdatomic.h string.h sys/stat.h") + r"""
enum { PC_TMP, PC_FILE, PC_USED }; enum { PC_SAVE_RETRYABLE, PC_SAVE_PERMANENT_SKIP };
static struct { int dir; size_t limit; } g_vkpc = { 7, 100 };
static _Atomic int g_state = 1; static int stat_error, errors[3], removed[3], renamed, checked;
#define nvlog(...) ((void)0)
static int fake_unlink(int dir, int file, int flags) {
    assert(dir == g_vkpc.dir && !flags); removed[file]++; errno = errors[file];
    return errno ? -1 : 0;
}
static int fake_stat(int dir, int file, struct stat *st, int flags) {
    assert(dir == g_vkpc.dir && file == PC_USED && st && flags == AT_SYMLINK_NOFOLLOW);
    assert(!renamed && !removed[PC_FILE] && !removed[PC_USED]); checked++; errno = stat_error;
    return errno ? -1 : 0;
}
static int fake_rename(int dir, int from, int dest, int to) {
    assert(checked == 1 && dir == g_vkpc.dir && dir == dest && from == PC_FILE && to == PC_USED); renamed++;
    return 0;
}
#define unlinkat fake_unlink
#define fstatat fake_stat
#define renameat fake_rename
static const char *load(void) {
""" + before_open + r"""
    return "open";
}
static int save(size_t n) {
""" + oversize + r"""
    return -1;
}
int main(void) {
    const int stat_cases[] = {0, EACCES, ENOENT}; const char *expected[] = {"previous_crash", "stat", "open"};
    for (int i = 0; i < 3; ++i) {
        stat_error = stat_cases[i]; errors[PC_FILE] = errors[PC_USED] = 0;
        checked = renamed = removed[PC_FILE] = removed[PC_USED] = 0; assert(!strcmp(load(), expected[i]));
        assert(checked == 1 && renamed == (stat_error == ENOENT));
        assert(removed[PC_FILE] == !stat_error && removed[PC_USED] == !stat_error);
    }
    /* When PC_USED exists and deleting PC_FILE fails, keep PC_USED intact across boots. */
    stat_error = 0; const int file_errs[] = {0, ENOENT, EIO};
    for (int i = 0; i < 3; ++i) {
        errors[PC_FILE] = file_errs[i]; errors[PC_USED] = 0;
        checked = renamed = removed[PC_FILE] = removed[PC_USED] = 0; assert(!strcmp(load(), "previous_crash"));
        assert(checked == 1 && !renamed && removed[PC_FILE] == 1);
        assert(removed[PC_USED] == (file_errs[i] != EIO));
    }
    errors[PC_FILE] = errors[PC_USED] = 0; removed[PC_FILE] = removed[PC_USED] = 0;
    assert(save(g_vkpc.limit) == -1 && !removed[PC_FILE] && !removed[PC_USED]);
    const int outcomes[] = {0, ENOENT, EIO};
    for (int i = 0; i < 3; ++i) for (int j = 0; j < 3; ++j) {
        errors[PC_FILE] = outcomes[i]; errors[PC_USED] = outcomes[j]; removed[PC_FILE] = removed[PC_USED] = 0;
        assert(save(g_vkpc.limit + 1) == (i == 2 || j == 2 ? PC_SAVE_RETRYABLE : PC_SAVE_PERMANENT_SKIP));
        assert(removed[PC_FILE] == 1 && removed[PC_USED] == 1);
    }
}
"""
        run_native("vkpc_files", src, "c", FLAGS)

    def test_process_guards(self):
        src = headers("assert.h string.h sys/types.h errno.h stdatomic.h") + r"""
typedef int BOOL; enum { NO, YES }; typedef enum { PC_OFF, PC_WS, PC_TEST } pc_scope;
static struct identity { uid_t u, eu; gid_t g, eg; int changed; const char *name; } id;
#define getuid() id.u
#define geteuid() id.eu
#define getgid() id.g
static int calls, failure;
#define getegid() (++calls, errno = failure, id.eg)
#define issetugid() id.changed
#define getprogname() id.name
static const char *test_force;
#define getenv(key) (strcmp(key, "XEMTL_FORCE_VK_PCACHE") ? NULL : test_force)
""" + function(self.library, "nvmtl_disk_cache_disallowed") + "\n" + function(self.header, "pc_get_scope") + r"""
int main(void) {
    const char *ws = "WindowServer"; id = (struct identity){0, 88, 0, 88, 1, ws};
    assert(!nvmtl_disk_cache_disallowed() && pc_get_scope() == PC_WS); test_force = "1";
    struct identity denied[] = {
        {1,88,0,88,0,ws}, {0,89,0,88,0,ws}, {0,88,1,88,0,ws}, {0,88,0,89,0,ws},
        {0,88,0,88,0,"WindowServerHelper"}, {0,88,0,88,0,NULL},
        {501,502,20,20,0,"app"}, {501,501,20,21,0,"app"}, {501,501,20,20,1,"app"},
        {501,501,20,20,0,"loginwindow"}
    };
    for (size_t i = 0; i < sizeof denied / sizeof *denied; ++i) {
        id = denied[i]; assert(nvmtl_disk_cache_disallowed() && pc_get_scope() == PC_OFF);
    }
    id = (struct identity){501,501,20,20,0,"app"};
    assert(!nvmtl_disk_cache_disallowed() && pc_get_scope() == PC_TEST); id = (struct identity){0,0,0,0,0,"app"};
    assert(pc_get_scope() == PC_OFF); id = (struct identity){501,501,20,20,0,"app"}; test_force = "10";
    assert(pc_get_scope() == PC_OFF); test_force = NULL; assert(pc_get_scope() == PC_OFF);
    id.name = NULL; assert(!nvmtl_disk_cache_disallowed());
    test_force = "1";
    id = (struct identity){501,501,20,(gid_t)-1,0,"com.apple.WebKit.GPU"};
    errno = EBUSY;
    assert(nvmtl_disk_cache_disallowed() && errno == EBUSY);
    assert(pc_get_scope() == PC_OFF && errno == EBUSY);
    failure = EPERM;
    calls = 0;
    id.changed = 1;
    assert(nvmtl_disk_cache_disallowed() && pc_get_scope() == PC_OFF);
    id.changed = 0; id.eu = 502;
    assert(nvmtl_disk_cache_disallowed() && pc_get_scope() == PC_OFF && !calls);
    id.eu = 501;
    assert(!nvmtl_disk_cache_disallowed() && errno == EBUSY && calls == 1);
    assert(!nvmtl_disk_cache_disallowed() && errno == EBUSY && calls == 1);
    assert(pc_get_scope() == PC_TEST && errno == EBUSY && calls == 2);
    id = (struct identity){0,88,0,(gid_t)-1,1,ws};
    assert(nvmtl_disk_cache_disallowed() && pc_get_scope() == PC_OFF);
}
"""
        run_native("vkpc_scope", src, "c", FLAGS)

    def test_nil_paths(self):
        lib = " ".join(self.library.split())
        for name in ("aircache", "spvcache"):
            self.assertIn(f"nvmtl_{name}_dir(void) {{ if (nvmtl_disk_cache_disallowed()) return nil;", lib)
        for method in ("nvmtl_aircache_path(NSData *air)", "nvmtl_idx_path(NSData *key)"):
            self.assertIn(method + " { NSString *ad = nvmtl_aircache_dir(); if (!ad) return nil;", lib)
        self.assertIn("if (dir) [[NSFileManager defaultManager] createDirectoryAtPath:dir ", lib)
        self.assertIn("if (!ad) return; NSString *beside = [[ad ", lib)
        self.assertIn("&& prog && *prog) own = [[@(ucd) stringByAppendingPathComponent:@(prog)]", lib)
        self.assertIn("if (cache && [memoryIR writeToFile:cache ", lib)
        self.assertIn("if (ll.length && cache) { NSString *ad = nvmtl_aircache_dir(); if (ad) { "
                      "[[NSFileManager defaultManager] createDirectoryAtPath:ad ", lib)
        self.assertIn("if (!ad) return nvmtl_lib_sha256(lib); NSString *rp = [ad stringByAppendingPathComponent:@(name)]; "
                      "if (!rp) return nvmtl_lib_sha256(lib);", lib)
        for var in ("tmp", "ad"):
            self.assertIn(f'{var} ? {var}.UTF8String : "(disabled)"', lib)
        self.assertNotIn("createDirectoryAtPath:nvmtl_aircache_dir()", lib)

    def test_init_and_handoff(self):
        vk = " ".join(self.vk.split())
        self.assertIn('#include "flmh_board_vkcache.h" static int nvmtl_vk_initialize(void)', vk)
        self.assertIn("pvkGetDeviceQueue(g_dev, g_qfam, 0, &g_queue); pc_init(&pp); g_state = 1; "
                      "if (g_vkpc.handoff) dispatch_source_merge_data(g_vkpc.changes, 1);", vk)
        init = function(self.header, "pc_init")
        steps = ["pc_get_scope()", "if (scope == PC_OFF) return;", "dispatch_source_set_event_handler(",
                 "dispatch_activate(g_vkpc.changes)", "pc_load(&ci)", "create(g_dev, &ci, NULL, &g_vkpc.cache)",
                 "ci.initialDataSize = 0;", "g_vkpc.handoff = ci.initialDataSize != 0;",
                 "if (g_vkpc.handoff) g_vkpc.deadline = g_vkpc.earliest + g_vkpc.max_defer;"]
        ordered(init, *steps)
        checkpoint = function(self.header, "pc_checkpoint")
        self.assertIn("if (!g_vkpc.handoff && generation == g_vkpc.handled) return;", checkpoint)
        self.assertLess(checkpoint.index("pc_save(generation)"), checkpoint.index("g_vkpc.handoff = false;"))
        created = function(self.header, "pc_created")
        self.assertLess(created.index("if (!g_vkpc.cache) return;"), created.index("atomic_fetch_add(&g_vkpc.generation, 1)"))
        self.assertIn("dispatch_source_merge_data(g_vkpc.changes, 1);", created)

    def test_pipeline_success_paths(self):
        # The first two macros exit on failure. The direct calls need explicit success checks.
        vk = " ".join(self.vk.split())
        calls = re.findall(r"(?:nvmtl_opaque_|pvk)Create(Graphics|Compute)Pipelines\(", vk)
        self.assertCountEqual(calls, ["Graphics", "Compute", "Compute", "Compute"])
        self.assertEqual(vk.count("pc_created();"), 4)
        for macro, kind, info in (("NVMTL_PIPELINE_STAGE", "Graphics", "gp"), ("VKCK", "Compute", "cpi")):
            self.assertIn(f"{macro}(nvmtl_opaque_Create{kind}Pipelines(g_dev, g_vkpc.cache, 1, &{info}, "
                          f'NULL, &out->pipe), "vkCreate{kind}Pipelines"); pc_created();', vk)
        self.assertIn("VkResult r = pvkCreateComputePipelines(g_dev, g_vkpc.cache, 1, &cpi, NULL, &found); "
                      "if (r == VK_SUCCESS) pc_created();", vk)
        self.assertIn("if (pvkCreateComputePipelines(g_dev, g_vkpc.cache, 1, &pi, NULL, &pipeline) == VK_SUCCESS) "
                      "{ pc_created();", vk)

    def test_log_prefix_only(self):
        device = self.files["XeMTLDevice.m"]
        old = " ".join(source(device, " -").split())
        new = " ".join(source(device).split())
        rate = "uint64_t rep; if (nvlog_dropped(fmt, &rep)) return;"
        key = "const int is_key = is_err ||"
        self.assertIn("void nvlog(const char *fmt, ...) { " + rate, old)
        self.assertIn(key, old)
        expected = old.replace(rate, 'const int vkpcache = strncmp(fmt, "vkpcache:", 9) == 0; '
                               'uint64_t rep = 0; if (!vkpcache && nvlog_dropped(fmt, &rep)) return;')
        self.assertEqual(new, expected.replace(key, "const int is_key = vkpcache || is_err ||"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
