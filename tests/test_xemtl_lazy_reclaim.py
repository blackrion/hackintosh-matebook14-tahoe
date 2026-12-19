"""Exercise the slice 46 startup and lease code without creating a GPU device."""
from pathlib import Path
import unittest

from _native import headers, run_native, WARN

PATCH = (Path(__file__).resolve().parents[1] / "subsystems/display-kms/patches/slices/"
         "46-xemtl-lazy-device-and-reclaim.patch").read_text()
CODE = "\n".join(line[1:] for line in PATCH.splitlines()
                 if line.startswith(("+", " ")) and not line.startswith("+++"))


def section(start, stop):
    pos = CODE.index(start)
    return CODE[pos:CODE.index(stop, pos)]


COMMON = headers("assert.h pthread.h stdatomic.h stdint.h stdlib.h string.h unistd.h")
COMMON += section("enum {\n    NVMTL_VK_COLD", "static void nvmtl_reclaim_prepare")
FLAGS = ["-std=gnu11", *WARN]


class LazyReclaim(unittest.TestCase):
    def test_device_access(self):
        probe = section("static int nvmtl_vk_probe_device_access(void)", "@implementation XeMTLDevice")
        self.assertNotRegex(probe, r"\bopen\s*\(")
        self.assertNotIn("IOConnectCall", probe)
        self.assertNotRegex(probe, r"\b(?:20|21)\b")
        guard = section("    if (!nvmtl_process_is_allowed())", "        [self nvmtlProbeGPUPass];")
        provider = section("static io_service_t g_nmx_accel;", "/* a process that starts Vulkan")
        self.assertLess(guard.index("nvmtl_vk_probe_device_access()"),
                        guard.index("nvmtl_vk_set_accelerator(port)"))
        self.assertLess(CODE.index(guard), CODE.index("gNVMTLMainDevice = self"))
        run_native("lazy_access", headers("assert.h pthread.h stdbool.h stdint.h string.h unistd.h") + r"""
typedef int io_service_t, io_connect_t, kern_return_t;
#define mach_port_t unsigned int
enum { KERN_SUCCESS, IO_OBJECT_NULL = 0, kIOMainPortDefault = 0, FLMH_BOARD_VENDOR_ID = 0x8086 };
enum { OK, DENIED, EMPTY, NO_SERVICE, ERROR_CONN, EAGER_FAIL };
static int mode, services, clients, opens, reads, retains, readable, marker;
static const char *nv, *xe;
static const char *env_lookup(const char *key) {
    if (!strcmp(key, "NVMTL_SANDBOX_XGDR")) return nv;
    if (!strcmp(key, "XEMTL_SANDBOX_XGDR")) return xe;
    assert(!strcmp(key, "XEMTL_EAGER_VK"));
    return mode == EAGER_FAIL ? "1" : NULL;
}
static int check_access(const char *path, int flags) {
    if (!strcmp(path, "/dev/dri/renderD128")) {
        assert(flags == R_OK);
        ++reads;
        return readable ? 0 : -1;
    }
    assert(flags == F_OK);
    if (!strcmp(path, "/Library/GPUBundles/nvmtl/enable-sandbox-xgdr")) return marker == 1 ? 0 : -1;
    assert(!strcmp(path, "/Library/GPUBundles/xemtl/enable-sandbox-xgdr"));
    return marker == 2 ? 0 : -1;
}
#define getenv env_lookup
#define getprogname() "ordinary"
#define access check_access
#define mach_task_self() 1
#define IOServiceMatching(name) (!strcmp(name, "NMXAccel"))
#define IOServiceGetMatchingService(port, match) (assert(match), mode == NO_SERVICE ? 0 : ++services)
static int IOServiceOpen(int svc, int task, unsigned type, int *conn) {
    assert(svc == 1 && task == 1 && type == 0x58474452u);
    ++opens;
    if (mode != DENIED && mode != EMPTY) *conn = ++clients;
    return mode == DENIED || mode == ERROR_CONN ? (int)0xe00002e2u : 0;
}
#define IOServiceClose(conn) do { assert((conn) == 1 && clients == 1); --clients; } while (0)
#define IOObjectRelease(svc) do { assert((svc) == 1 && services == 1); --services; } while (0)
#define IOObjectConformsTo(port, name) (!strcmp(name, "NMXAccel"))
#define IOObjectRetain(port) (assert((port) == 7), ++retains, KERN_SUCCESS)
#define nvmtl_pci_vendor_of(port) FLMH_BOARD_VENDOR_ID
static pthread_mutex_t g_provider_lock = PTHREAD_MUTEX_INITIALIZER;
""" + probe + provider + """
#define nil 0
#define nvlog(...) ((void)0)
#define nvmtl_process_is_allowed() 1
#define nvmtl_vk_vendor() FLMH_BOARD_VENDOR_ID
#define nvmtl_vk_working_set() 0
#define nvmtl_install_hw_resource_pools(dev) ((void)0)
#define nvmtl_vk_ensure_ready() (mode == EAGER_FAIL)
static int init_device(int port) {
""" + guard + """
    }
    return 1;
}
static void check(int scenario, int expect, int expected_opens, int expected_reads) {
    mode = scenario;
    opens = reads = retains = g_nmx_accel = 0;
    assert(init_device(7) == expect);
    assert(opens == expected_opens && reads == expected_reads);
    assert(!services && !clients);
    assert(retains == expect && g_nmx_accel == (expect ? 7 : 0));
}
int main(void) {
    nv = "1";
    readable = 1;
    check(OK, 1, 1, 0);
    check(DENIED, 0, 1, 0);
    check(ERROR_CONN, 0, 1, 0);
    check(EMPTY, 0, 1, 0);
    check(NO_SERVICE, 0, 0, 0);
    check(EAGER_FAIL, 0, 0, 0);
    nv = NULL;
    xe = "1";
    check(OK, 1, 1, 0);
    xe = NULL;
    for (marker = 1; marker <= 2; ++marker) check(OK, 1, 1, 0);
    marker = 0;
    check(OK, 1, 0, 1);
    readable = 0;
    check(OK, 0, 0, 1);
    marker = 1;
    nv = "0";
    xe = "1";
    check(OK, 0, 0, 1);
    g_nmx_accel = 42;
    nv = "1";
    mode = DENIED;
    assert(!init_device(7) && g_nmx_accel == 42 && !retains && !services && !clients);
}
""", "c", FLAGS)

    def test_startup(self):
        start = section("static pthread_mutex_t g_start_lock", "int nvmtl_vk_init(void) {")
        harness = COMMON + r"""
#define VK_NULL_HANDLE NULL
static void *g_pdev;
static int g_budget_stale, queries;
""" + section("static int nvmtl_budget_ready(void)", "static uint64_t cb, cu, when") + r"""
    // Replace the ICD and cache after the actual budget guard.
    ++queries;
    *budget = 64;
    *used = 16;
    return 1;
}
static int nvmtl_vk_vram_wall0(uint64_t want, uint64_t *free_out,
                               uint64_t *b, uint64_t *u, int *m) {
    uint64_t budget, used;
    assert(!b && !u && !m);
    assert(g_budget_stale && nvmtl_vk_vram_budget(&budget, &used));
    g_budget_stale = 0;
    if (free_out) *free_out = budget - used;
    return want > budget - used;
}
""" + section("int nvmtl_vk_vram_room(uint64_t want)", "uint64_t nvmtl_vk_vram_headroom") + r"""
static void check_no_budget(void) {
    uint64_t budget = 1, used = 1;
    int before = queries;
    assert(!nvmtl_vk_vram_room(1) && !nvmtl_vk_vram_free_now());
    assert(!nvmtl_vk_vram_budget(&budget, &used));
    assert(!budget && !used && !g_budget_stale && queries == before);
}
static atomic_int paused, resume;
typedef struct { int partial; } nvmtl_builder;
static struct { int handoff, changes; } g_vkpc;
#define nvmtl_loss_event(...) ((void)0)
#define nvmtl_loss_bootstrap_env() ((void)0)
#define nvmtl_gl_caps_enable() ((void)0)
#define dispatch_source_merge_data(a,b) ((void)(a))
static atomic_int starts, drops, activated, prepared, entered;
static int published;
int nvmtl_vk_ensure_ready(void);
static int nvmtl_vk_initialize(nvmtl_builder *b) {
    assert(++starts == 1);
    assert(g_state == NVMTL_VK_STARTING && nvmtl_vk_ensure_ready() == -1);
    b->partial = 1;
    while (entered < 32) usleep(100);
    g_pdev = &published; // A handle alone must never authorize a query.
    paused = 1;
    while (!resume) usleep(100);
    if (FAIL) return -1;
    published = 42;
    return 0;
}
static void nvmtl_builder_discard(nvmtl_builder *b) { assert(b->partial); ++drops; }
static void nvmtl_reclaim_prepare(void) { ++prepared; }
static void nvmtl_reclaim_activate(void) { ++activated; }
""" + start + r"""
static void *worker(void *arg) {
    ++entered;
    assert(nvmtl_vk_ensure_ready() == -FAIL);
    if (FAIL) assert(drops == 1 && g_state == NVMTL_VK_UNAVAILABLE);
    else assert(published == 42 && prepared == 1 && g_state == NVMTL_VK_READY);
    return arg;
}
int main(void) {
    alarm(10);
    check_no_budget();
    pthread_t t[32];
    for (int i=0; i<32; ++i) assert(!pthread_create(t+i, NULL, worker, NULL));
    while (!paused) usleep(100);
    assert(g_state == NVMTL_VK_STARTING);
    check_no_budget();
    resume = 1;
    for (int i=0; i<32; ++i) assert(!pthread_join(t[i], NULL));
    assert(activated == !FAIL && drops == FAIL);
    if (!FAIL) {
        g_pdev = NULL;
        check_no_budget();
        g_pdev = &published;
        assert(nvmtl_vk_vram_room(48) && !nvmtl_vk_vram_room(49));
        assert(nvmtl_vk_vram_free_now() == 48 && queries == 3);
        g_state = NVMTL_VK_LOST;
    }
    check_no_budget();
    assert(nvmtl_vk_ensure_ready() == -1 && starts == 1);
}
"""
        for failure in (0, 1):
            run_native("lazy_start", harness, "c", FLAGS + [f"-DFAIL={failure}"])

    def test_stage_generation_and_quarantine(self):
        lease = section("#define NVMTL_STAGE_SLOTS", "int nvmtl_vk_format_is_storage")
        trim = section("static void nvmtl_trim_stage(void)", "static void nvmtl_trim_returned")
        run_native("stage_lease", COMMON + r"""
typedef struct { int buf; size_t size, alloc; } nvk_buffer;
static int made, freed;
static int nvmtl_vk_ensure_ready(void) { return g_state != NVMTL_VK_READY; }
static void nvmtl_idle_touch(void) {}
static int nvmtl_buffer_alloc(size_t n, int host, nvk_buffer *b, int standalone) {
    assert(host && standalone);
    *b = (nvk_buffer){++made,n,n};
    return 0;
}
static void nvmtl_vk_buffer_destroy(nvk_buffer *b);
""" + lease + trim + r"""
static void nvmtl_vk_buffer_destroy(nvk_buffer *b) {
    assert(!pthread_mutex_trylock(&g_stage_lock));
    pthread_mutex_unlock(&g_stage_lock);
    assert(b->buf);
    ++freed;
}
static void *pressure(void *arg) { nvmtl_trim_stage(); return arg; }
int main(void) {
    g_state = NVMTL_VK_READY;
    nvmtl_lease outer={0}, inner={0}, lost={0};
    assert(!nvmtl_stage_borrow(&outer,512));
    assert(!nvmtl_stage_borrow(&inner,256));
    assert(outer.buf.buf != inner.buf.buf);
    nvmtl_stage_return(&inner);
    assert(g_active_lease == &outer && g_stage_bytes == 256);
    pthread_t t;
    assert(!pthread_create(&t,NULL,pressure,NULL));
    assert(!pthread_join(t,NULL));
    assert(freed == 1 && g_stage_bytes == 0 && outer.buf.buf);
    nvmtl_stage_return(&outer);
    assert(!g_active_lease && freed == 2 && !g_stage_count);
    nvmtl_lease many[12]={0};
    for (int i=0;i<12;i++) assert(!nvmtl_stage_borrow(many+i,4096));
    for (int i=11;i>=0;i--) nvmtl_stage_return(many+i);
    assert(g_stage_count == NVMTL_STAGE_SLOTS && g_stage_bytes == 8*4096);
    assert(!nvmtl_stage_borrow(&lost,128) && made == 14);
    memset(&lost.buf,0,sizeof lost.buf); // nvmtl_syncup_lost took the handles
    nvmtl_stage_return(&lost);
    nvmtl_trim_stage();
    assert(!g_stage_count && freed == made-1);
    nvmtl_lease big={0};
    assert(!nvmtl_stage_borrow(&big,NVMTL_STAGE_LIMIT+1));
    nvmtl_stage_return(&big);
    assert(!g_stage_count && freed == made-1);
}
""", "c", FLAGS)

    def test_idle_and_pressure(self):
        run = section("static void nvmtl_trim_run", "static void nvmtl_request_trim")
        order = [run.index(step) for step in ("trim_bpark", "trim_blocks", "trim_arenas",
                                               "trim_stage", "trim_returned", "g_trim_anv")]
        self.assertEqual(order, sorted(order))
        worker = CODE[CODE.index("static void nvmtl_trim_blocks"):]
        for forbidden in ("WaitForFences", "WaitIdle", "g_submit_lock", "g_fence_defer"):
            self.assertNotIn(forbidden, worker)
        self.assertEqual(worker.count("DISPATCH_SOURCE_TYPE_TIMER"), 1)
        self.assertEqual(worker.count("DISPATCH_SOURCE_TYPE_MEMORYPRESSURE"), 1)
        self.assertIn("typedef uint64_t (*nvmtl_trim_anv_fn)(VkDevice);", CODE)
        self.assertIn("g_trim_anv = (nvmtl_trim_anv_fn)dlsym", worker)
        self.assertIn('dlsym(g_lib, "anv_xemtl_trim_bo_cache")', worker)
        self.assertIn("dispatch_source_merge_data(g_trim_work, 1)", worker)
        self.assertIn("if (b->nlive)", worker)
        self.assertIn("if (a->live)", worker)
        self.assertEqual(CODE.count("cleanup(nvmtl_stage_return)"), 4)
        self.assertEqual(CODE.count("nvmtl_syncup_lost(img, &lease.buf,"), 4)

    def test_shell(self):
        self.assertIn('getenv("XEMTL_EAGER_VK")', CODE)
        self.assertIn('!strcmp(getprogname() ?: "", "WindowServer")', CODE)
        self.assertIn("return nvmtl_board_memory() / 4;", CODE)
        self.assertIn("g_state == NVMTL_VK_COLD ? 0 : atomic_load(&g_alloc_bytes)", CODE)
        self.assertNotIn("pthread_once(&g_vk_once", CODE)
        self.assertNotIn("pthread_getspecific(g_stage_key)", CODE)
        self.assertNotIn("pthread_getspecific(g_upstage_key)", CODE)
        self.assertNotIn("nvmtl_vk_init()", section("- (NSString *)name {", "if (xemtl_ws_neutral_name()"))
        self.assertIn("- (BOOL)supportsRaytracing { return YES; }", CODE)


if __name__ == "__main__":
    unittest.main()
