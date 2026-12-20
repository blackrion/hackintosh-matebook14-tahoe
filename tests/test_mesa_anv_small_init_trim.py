#!/usr/bin/env python3
"""Compile the allocator patch against small, instrumented Mesa stand-ins."""
from _native import SANITIZE, headers, run_native
from _paths import postimage, run_cases
import build_mesa_anv_flmh as mesa

PATCH = next(p for p in mesa.MESA_PATCHES if p.name == "mesa-anv-small-init-and-trim.patch")
CODE = postimage(PATCH.read_text(), "src/intel/vulkan/anv_allocator.c")
FLAGS = ["-std=gnu11", "-O1", "-pthread", *SANITIZE]
INC = headers("assert.h stdint.h stdlib.h string.h pthread.h stdatomic.h")


def test_series():
    names = [p.name for p in mesa.MESA_PATCHES]
    for dep in ("mesa-anv-darwin-state-table.patch", "mesa-anv-bo-pool-cap.patch"):
        assert names.index(dep) < names.index(PATCH.name)
    assert "_anv_xemtl_trim_bo_cache" in mesa.REQUIRED_EXPORTS
    assert b"ANV_DARWIN_SMALL_INIT" in mesa.REQUIRED_STRINGS
    assert "struct anv_bo *bo = anv_darwin_bo_pool_pop(pool, bucket);" in CODE


def test_pool_zeroing_preserves_custom_allocators():
    patch = next(p for p in mesa.MESA_PATCHES if p.name == "mesa-anv-descriptor-layout-and-demand-zero.patch")
    layout = postimage(patch.read_text(), "src/intel/vulkan/anv_descriptor_set.c")
    assert layout.count("mutable_info, info_idx") == 2
    code = postimage(patch.read_text(), "src/vulkan/runtime/vk_object.c")
    body = code[code.index("   void *ptr;") : code.index("   if (ptr == NULL)")]
    run_native("anv_demand_zero", INC + r"""
#ifndef __APPLE__
#define __APPLE__ 1
#endif
enum { VK_OBJECT_TYPE_DESCRIPTOR_POOL = 1, VK_SYSTEM_ALLOCATION_SCOPE_OBJECT = 2 };
struct alloc { int pfnAllocation, pfnFree; };
struct device { struct alloc alloc; };
static const struct alloc builtin = {1, 2};
static const struct alloc *vk_default_allocator(void) { return &builtin; }
static unsigned calls;
static void *vk_zalloc2(const struct alloc *d, const struct alloc *a, size_t size, int align, int scope) {
    assert(d && align == 8 && scope == VK_SYSTEM_ALLOCATION_SCOPE_OBJECT);
    ++calls;
    return a && !a->pfnAllocation ? NULL : calloc(1, size);
}
static void *allocate(struct device *device, const struct alloc *alloc, int obj_type) {
    size_t size = 16384;
""" + body + r"""
    return ptr;
}
int main(void) {
    struct device d = {builtin};
    unsigned char *ptr = allocate(&d, NULL, 1);
    assert(ptr && calls == 0 && (uintptr_t)ptr % 8 == 0);
    for (int i = 0; i < 16384; ++i) assert(ptr[i] == 0);
    free(ptr);
    free(allocate(&d, NULL, 0));
    free(allocate(&d, &builtin, 1));
    assert(!allocate(&d, &(struct alloc){0, 2}, 1));
    d.alloc = (struct alloc){3, 2};
    free(allocate(&d, NULL, 1));
    d.alloc = (struct alloc){1, 3};
    free(allocate(&d, NULL, 1));
    assert(calls == 5);
}
""", "c", FLAGS)


def test_initial_size():
    body = CODE[:CODE.index("   pool->name = name;")]
    run_native("anv_initial", INC + r"""
#ifndef __APPLE__
#define __APPLE__ 1
#endif
#define MAX2(a,b) ((a)>(b)?(a):(b))
#define align(x,a) (((x)+(a)-1)&~((a)-1))
#define INTEL_KMD_TYPE_I915 1
#define MAX_CUSTOM_BORDER_COLORS 4096
#define util_is_power_of_two_nonzero(x) ((x) && !((x)&((x)-1)))
#define anv_device_has_perf_improvement_with_2mb_pages(d) ((d)->info->verx10>=110)
struct gfx8_border_color { char data[64]; };
struct pool { unsigned block_size; };
struct info { unsigned mem_alignment, verx10, kmd_type; };
struct device { struct info *info; struct pool dynamic_state_pool, aux_tt_pool; };
static unsigned initial(struct device *device, struct pool *pool, struct pool *params)
""" + body + r"""
   return initial_size;
}
int main(void) {
   struct info info = {65536, 125, INTEL_KMD_TYPE_I915};
   struct device d = {&info, {16384}, {16384}};
   struct pool p = {4096};
   unsetenv("ANV_DARWIN_SMALL_INIT");
   assert(initial(&d,&p,&p)==65536);
   assert(initial(&d,&d.dynamic_state_pool,&d.dynamic_state_pool)==262144);
   assert(initial(&d,&d.aux_tt_pool,&d.aux_tt_pool)==1048576);
   p.block_size=65536;
   assert(initial(&d,&p,&p)==1048576);
   p.block_size=1024;
   assert(initial(&d,&p,&p)==65536);
   setenv("ANV_DARWIN_SMALL_INIT","0",1);
   assert(initial(&d,&p,&p)==2097152);
   setenv("ANV_DARWIN_SMALL_INIT","1",1);
   assert(initial(&d,&p,&p)==65536);
   info.kmd_type=2;
   assert(initial(&d,&p,&p)==2097152);
}
""", "c", FLAGS)


def test_trim():
    body = CODE[CODE.index("static struct anv_bo *\nanv_darwin_bo_pool_pop"):]
    body = body.split("#endif", 1)[0]
    assert 'visibility("default")' in body
    run_native("anv_trim", INC + r"""
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define ANV_FROM_HANDLE(t,d,h) struct t *d=(h)
#define VK_NULL_HANDLE NULL
#define VG(x)
#define unlikely(x) (x)
#define p_atomic_read(x) __atomic_load_n(x,__ATOMIC_RELAXED)
#define simple_mtx_lock pthread_mutex_lock
#define simple_mtx_unlock pthread_mutex_unlock
typedef struct anv_device *VkDevice;
struct anv_bo { uint32_t gem_handle, refcount; uint64_t size; atomic_int released; };
struct list { struct anv_bo *head; };
struct anv_bo_pool {
   VkDevice device;
   struct list free_list[16];
   uint32_t free_count[16];
   pthread_mutex_t pop_mutex;
};
struct anv_device {
   struct anv_bo_pool batch_bo_pool, utrace_bo_pool, bvh_bo_pool;
   struct { struct { int KHR_acceleration_structure; } enabled_extensions; } vk;
};
static struct anv_device dev;
static struct anv_bo bos[49];
static struct anv_bo *util_sparse_array_free_list_pop_elem(struct list *l) {
   struct anv_bo *bo=l->head;
   l->head=NULL;
   return bo;
}
static void util_sparse_array_free_list_push(struct list *l,uint32_t *id,unsigned n) {
   assert(n==1 && !l->head);
   l->head=&bos[*id];
}
static void anv_device_release_bo(VkDevice d,struct anv_bo *bo) {
   assert(d==&dev && bo->refcount==1 && !atomic_exchange(&bo->released,1));
}
""" + body + r"""
static _Atomic uint64_t sum;
static void *drain(void *arg) {
   atomic_fetch_add(&sum,anv_xemtl_trim_bo_cache(arg));
   return NULL;
}
int main(void) {
   assert(!anv_xemtl_trim_bo_cache(NULL));
   struct anv_bo_pool *p[]={&dev.batch_bo_pool,&dev.utrace_bo_pool,&dev.bvh_bo_pool};
   uint64_t expected=0;
   for(unsigned i=0;i<3;i++) {
      p[i]->device=&dev;
      pthread_mutex_init(&p[i]->pop_mutex,NULL);
      for(unsigned b=0;b<16;b++) {
         unsigned id=i*16+b;
         bos[id]=(struct anv_bo){id,1,4096ull<<b,0};
         expected+=bos[id].size;
         p[i]->free_list[b].head=&bos[id];
         p[i]->free_count[b]=1;
      }
   }
   bos[0].refcount=2;
   /* Count reserved but entry not published. */
   p[0]->free_count[1]++;
   pthread_t threads[4];
   for(int i=0;i<4;i++) assert(!pthread_create(&threads[i],NULL,drain,&dev));
   for(int i=0;i<4;i++) assert(!pthread_join(threads[i],NULL));
   assert(sum==expected/3*2-4096 && !bos[0].released && !bos[32].released);
   assert(p[0]->free_count[0]==1 && p[0]->free_count[1]==1);
   bos[0].refcount=1;
   bos[48]=(struct anv_bo){48,1,8192,0};
   p[0]->free_list[1].head=&bos[48];
   dev.vk.enabled_extensions.KHR_acceleration_structure=1;
   assert(anv_xemtl_trim_bo_cache(&dev)==expected/3+4096+8192);
   assert(!anv_xemtl_trim_bo_cache(&dev));
   for(unsigned i=0;i<3;i++)
      for(unsigned b=0;b<16;b++) assert(!p[i]->free_count[b]);
   for(unsigned i=0;i<49;i++) assert(bos[i].released);
}
""", "c", FLAGS)


if __name__ == "__main__":
    run_cases(globals())
