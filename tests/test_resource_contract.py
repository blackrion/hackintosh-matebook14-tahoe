#!/usr/bin/env python3
"""Offline display contract. Compile replayed production code, inject scheduling,
DMA, register samples and transport failures. No GPU or live selector calls.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'tests'), str(REPO / 'platform/tools')]


def replay(dest):
    import upstream_canary as uc
    config = json.loads((REPO / 'platform/manifest.json').read_text())
    for target in uc.load_targets(config):
        if not target['upstream'].startswith('wtl_nvidia_gfx_'):
            continue
        result = uc.run_target(target, dest, REPO, pins=Path(os.environ['FLMH_CANARY_PINS']).resolve())
        bad = [p for p in result['patches'] if p['status'] != 'ok']
        if result['error'] or bad or len(result['patches']) != len(target['patches']):
            raise RuntimeError(result['error'] or bad or 'incomplete replay')
        tree, = dest.glob('.canary-' + target['name'] + '-????????')
        tree.rename(dest / target['upstream'].split('_')[-1])


def source(path):
    data = path.read_text()

    def extract(start, end=None):
        lo = data.index(start)
        hi = data.index(end, lo + len(start)) if end else data.index('\n', lo)
        line = data.count('\n', 0, lo) + 1
        return f'\n#line {line} "{path.name}"\n' + data[lo:hi] + '\n'
    return extract


def run(dest, name, code, objc=False):
    exe = dest / name
    flags = (['clang++', '-std=c++17', '-fobjc-arc', '-framework', 'Foundation',
              '-Wno-deprecated-declarations', '-x', 'objective-c++'] if objc else
             ['clang', '-std=gnu11', '-x', 'c'])
    subprocess.run([*flags, '-O1', '-fno-modules', '-', '-o', exe], input=code,
                   cwd=dest, text=True, check=True, timeout=60)
    proc = subprocess.run([exe], cwd=dest, text=True, capture_output=True, timeout=15)
    if proc.returncode:
        raise RuntimeError(f'{name} rc={proc.returncode}\n{proc.stdout}{proc.stderr}')
    return proc.stdout.splitlines()


def rw_and_witness(rw, v):
    # xg_surf_rw.h 全文。只替换底层分配、计数及 DMA 回调，第二条门闩可注入 ENOMEM。
    return r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <unistd.h>
#include <time.h>
#include <sched.h>
typedef long atomic64_t;
#define atomic64_inc(p) (++*(p))
#define atomic64_add(v,p) (*(p)+=(v))
static long xg_surf_sync_signaled,xg_surf_sync_same,xg_surf_sync_waits,xg_surf_sync_execs;
#define kvfree free
#define mutex_lock(x) ((void)0)
#define mutex_unlock(x) ((void)0)
#define GFP_ATOMIC 1
#define I915_SCHED_HAS_EXTERNAL_CHAIN 1
#define DMA_FENCE_FLAG_SIGNALED_BIT 0
#define test_bit(b,p) ((*(p) >> (b)) & 1)
static void *xg_surf_alloc(size_t n,size_t s,bool zero){return zero?calloc(n,s):malloc(n*s);}
struct dma_fence {unsigned context,flags; int refs;};
struct i915_request { struct {int flags;} sched; int submit; };
static struct dma_fence *dma_fence_get(struct dma_fence *f){f->refs++;return f;}
static void dma_fence_put(struct dma_fence *f){if(f) assert(--f->refs>=0);}
static int nth,fail_at,mask;
static int i915_sw_fence_await_dma_fence(int *s,struct dma_fence *f,int timer,int flags){
    assert(!timer && flags==GFP_ATOMIC);
    if(++nth==fail_at)return -ENOMEM;
    mask |= 1<<f->context; return 1;
}
""" + rw.read_text() + r"""
static int submit(struct xg_rw *state,struct dma_fence *f,bool wr,int fail){
    struct i915_request req={0}; struct xg_touch t[2]={0}; unsigned n=0;
    xg_touch_add(t,&n,state,false); xg_touch_add(t,&n,state,wr);
    assert(n==1 && t->write==wr);
    nth=mask=0;fail_at=fail;
    return xg_rw_submit(t,n,&req,f);
}
// nvmtl_vk.c，模拟已成功的 VkFence、缺失或正常的 GPU 写回。
typedef struct page {struct page *next; struct {uint64_t alloc,size;} buffer;} nvmtl_address_page;
typedef struct {uint32_t wseq;nvmtl_address_page *address_pages;} nvk_cmdbuf;
typedef struct {void *map;} nvk_buffer;
static uint32_t slot;
static int g_state=1;static _Atomic int g_keep_retired;
static int nvmtl_keep_on(void){return !atomic_load(&g_keep_retired);}
static uint32_t nvmtl_wit_read(uint32_t s){return slot;}
#define nvlog(...) ((void)0)
#define nvmtl_loss_mark_down(...) (g_state=-1)
""" + v('#define NVMTL_WIT_SLOTS', 'static int nvmtl_wit_ready') + v('static uint64_t g_wit_overtaken;', 'static int g_perf_on') + r"""
static int finish(nvk_cmdbuf *c) {
    struct {int begun; nvk_cmdbuf cb;} obj={0}, *pre=&obj;
""" + v('if (c->wseq && c->wseq != NVMTL_WSEQ_BLIND && c->wseq != NVMTL_WSEQ_LOST) {\n        /* Adapted', 'c->timing.host_after_ns') + r"""
    return 0;
}
int main(void){
    struct xg_rw s={0};struct dma_fence a={1},b={2},w={3},retry={4},reader={5};
    assert(!submit(&s,&a,false,0) && !mask);
    assert(!submit(&s,&b,false,0) && !mask);
    assert(submit(&s,&w,true,2)==-ENOMEM && nth==2 && !s.writer && !w.refs && a.refs==1 && b.refs==1);
    assert(!submit(&s,&retry,true,0) && mask==6 && !a.refs && !b.refs);
    assert(!submit(&s,&reader,false,0) && mask==16);
    xg_rw_fini(&s); assert(!retry.refs && !reader.refs);
    puts("PASS C RW two readers -> gate #2 fails -> retry waits both");
    setenv("XEMTL_WIT_WAIT_MS","0",1); g_wit_state=1;
    nvmtl_address_page page={NULL,{4096,4096}};
    for(unsigned i=1;i<=2;i++){
        nvk_cmdbuf c={i,&page};
        assert(finish(&c)==-2 && c.wseq==NVMTL_WSEQ_LOST && g_state==1 && !nvmtl_keep_on());
    }
    nvk_cmdbuf good={3,&page};slot=3;
    assert(!finish(&good) && !good.wseq && g_wit_lost==2 && g_wit_quarantined_bytes==8192);
    puts("PASS C witness LOST x2 -> -2 x2, charged=8192, next good retires");
}
"""


# 单条在册的 BO。list_* 在单元素链表上实现删除和移交，真实 pin、close 判断来自 xg_i915_map.c。
SCAN = r"""
#include <assert.h>
#include <errno.h>
typedef uint32_t u32; typedef uint64_t u64;
struct list_head {void *entry;};
struct drm_i915_gem_object {int pins,refs;};
#define LIST_HEAD(name) list_head name={}
#define DEFINE_MUTEX(name) int name
#define mutex_lock(x) ((void)0)
#define mutex_unlock(x) ((void)0)
#define list_for_each_entry(e,h,l) for((e)=(xg_scan*)(h)->entry;(e);(e)=nullptr)
#define list_for_each_entry_safe(e,t,h,l) list_for_each_entry(e,h,l)
#define list_del(linkptr) (xg_scans.entry=nullptr)
#define list_move(linkptr,h) do{(h)->entry=xg_scans.entry; xg_scans.entry=nullptr;}while(0)
#define kfree(p) ((void)0)
#define i915_gem_object_unpin_pages(o) assert(--(o)->pins==0)
#define i915_gem_object_put(o) assert(--(o)->refs==0)
"""
BRIDGE = r"""
static xg_scan scan;
static drm_i915_gem_object gem;
static int client;
static bool failPinDrop, loseReply, failPhys;
static void exported(unsigned token){
    assert(!xg_scans.entry);gem={1,1};scan={};
    scan.key=&client;scan.token=token;scan.obj=&gem;xg_scans.entry=&scan;
}
static IOReturn nvAccelResidentCall(const char *what,void *a,void *b,void *slot,void *out){
    unsigned tok=(uintptr_t)a;assert(tok==scan.token);
    if(!strcmp(what,"xgScanoutPin")){
        if(!b && failPinDrop)return kIOReturnNoMemory;
        int rc=xg_scanout_bo_pin(tok,b!=nullptr,(uintptr_t)slot,(uintptr_t)out);
        if(!b && loseReply)return kIOReturnNoMemory;
        return rc ? kIOReturnNotFound : kIOReturnSuccess;
    }
    assert(!strcmp(what,"xgScanoutPhys") && scan.accel_refs);
    if(failPhys)return kIOReturnNoMemory;
    auto *size=(unsigned long long*)out;
    size[0]=1024;size[1]=4194304;memset(b,0,8192);return 0;
}
struct OSObject {int refs=1;void retain(){++refs;}void release(){--refs;}};
struct IOSurface:OSObject {unsigned id;unsigned getSurfaceID(){return id;}};
struct IOMemoryDescriptor:OSObject {void complete(int){}};
#define kIODirectionNone 0
#define IOMalloc malloc
#define IOFree(p,n) free(p)
static unsigned liveA,liveB,gXeJoinerDelta=4096;
static bool gXeJoined;
#define NV_PLANE_SURFLIVE_B 0x711ac
static unsigned nvXeRd(unsigned reg){return reg==NV_PLANE_SURFLIVE_B?liveB:liveA;}
"""


def publication(o):
    # Keep the actual SurfaceOut entry point and private copy/lock/unlock path.
    # Only the platform APIs, Vulkan transport and shared VRAM bookkeeping are stubs.
    return r"""
extern "C" uint32_t IOSurfaceGetID(void *surf);
static int readbackError, readbacks;
static bool earlyOrdering=true;
static int nvmtl_noseed(){return 0;}
enum {kIOSurfaceLockReadOnly=1,kIOSurfaceLockAvoidSync=2};
static int IOSurfaceLock(void *s,unsigned opt,void*){
    unsigned sid=(uintptr_t)s;
    assert(opt & kIOSurfaceLockAvoidSync);
    assert(!nvSurfPageoffReady(sid));
    assert(nvSurfWaitReadyEx(sid,100,true,gSurfPendSeqNow)==kSurfTimeout);
    return 0;
}
static void *IOSurfaceGetBaseAddressOfPlane(void *s,unsigned){return s;}
static size_t IOSurfaceGetBytesPerRowOfPlane(void*,unsigned){return 4096;}
static int IOSurfaceUnlock(void*,unsigned,uint32_t*){return 0;}
static unsigned IOSurfaceGetSeed(void*){return 42;}
static unsigned nvmtl_vram_gen(void*,unsigned){return 0;}
static int nvmtl_surface_host_xfer(id,size_t,int){return -1;}
static int nvmtl_vk_image_read(int,void*,void*,size_t){++readbacks;return readbackError;}
#define nvmtl_frame_dump(...) ((void)0)
#define nvmtl_vram_tag_set(...) ((void)0)
@implementation XeMTLTexture
- (BOOL)nvmtlSurfaceOutDirtied:(BOOL)dirtied {
    if (dirtied) return YES;
    XeMTLTexture *r = _parent ?: self;
    uint64_t t0=clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
""" + o('uint32_t lockopt = (nvmtl_noseed() ? kIOSurfaceLockReadOnly : 0) | kIOSurfaceLockAvoidSync;',
        '\n    }\n}\n- (NSUInteger)width') + r"""
}
""" + o('- (BOOL)nvmtlSurfaceOut { return [self nvmtlSurfaceOutDirtied:NO]; }') + r"""
- (BOOL)nvmtlTryPoCurrent { return NO; }
@end
"""


def marks(n, e, v, o, d):
    # Reuse only the object/lock stubs. Run both selector routes from the replay.
    from test_slice24_mixed_marks import HARNESS
    h = HARNESS.split('static int fails = 0;')[0]
    h = h.replace('static void IOLockSleepDeadline(', '''
static dispatch_semaphore_t enteredWait;
static thread_local bool observePageoff;
static void IOLockSleepDeadline(''').replace('  uint64_t now=abs_now();', '''
  if(observePageoff)dispatch_semaphore_signal(enteredWait);
  uint64_t now=abs_now();''')
    h = h.replace('unsigned _plane;', 'unsigned _plane,_protWriters; BOOL _protIsolated; uint64_t _protTouched;')
    h = h.replace('static void OSAddAtomic64', 'static SInt64 OSAddAtomic64').replace(
        '__atomic_add_fetch((volatile int64_t*)p', 'return __atomic_fetch_add((volatile int64_t*)p')
    h = h.replace('id waitEvent;', 'id waitEvent,signalEvent; NSArray *signals; struct {void *cb;} commands;')
    h = h.replace('BOOL _submissionFailed;', '''BOOL _submissionFailed,_protAssociated,_uncertainSubmission,_admissionFailed;
    NSUInteger _nextPart; NSMutableDictionary *_protPending; NSError *_error;''')
    h = h.replace('@implementation XeMTLCommandBuffer @end', '''@implementation XeMTLCommandBuffer
- (void)nvmtlRecordEncodingError:(NSError*)err { assert(err); _error=err; _submissionFailed=YES; }
- (NSError*)error { return _error; }
@end''')
    h = h[:h.index('// ---- selector boundary')] + h[h.index('extern "C" int nvmtl_vk_tile4_note_dim'):]
    h = h[:h.index('static void nvmtl_ws_mark(')] + h[h.index('static BOOL nvmtl_ws_surface_wait('):]
    h = h.replace('unsigned _plane,', 'int _q; unsigned _surfSeed,_surfGen; BOOL _surfSynced; '
                  'BOOL _protCcs,_protContentValid,_protFailed; NSObject *_protLock; uint64_t _protGen; '
                  'struct {unsigned w,h,bpp,ccs_sid,ccs_token,ccs_registered; uint64_t protected_gen,ccs_bo_bytes;} _i; unsigned _plane,')
    h = h[:h.index('@implementation XeMTLTexture')] + publication(o) + h[h.index('@interface XeMTLSubmissionPart'):]
    h = h.replace('static BOOL nvmtl_ws_surface_wait(void) { return YES; }',
                  'static BOOL nvmtl_ws_surface_wait(void) { return earlyOrdering; }')
    h = (h[:h.index('@interface XeMTLSurfaceHolds')]
         + e('@interface XeMTLSurfaceHolds', '// §37.29: a composite')
         + h[h.index('static void nvmtl_ws_late_note'):h.index('static BOOL nvmtl_ws_publish_settled')]
         + h[h.index('@@PLUGIN@@'):])
    extra = r"""
#define MTLCommandBufferErrorDomain @"Metal"
#define MTLCommandBufferErrorInternal 1
#include <objc/message.h>
#include <assert.h>
static BOOL nvmtl_prot_pin(XeMTLTexture*,int,BOOL,BOOL);
static NSObject *nvmtl_prot_table(void);
static void nvmtl_prot_isolate(XeMTLTexture*);
static int nvmtl_vk_ccs_on(){return 1;}
static void nvmtl_prot_error(XeMTLTexture*,XeMTLCommandBuffer*,const char*){assert(false);}
static NSMutableArray<XeMTLCommandBuffer *> *nvmtl_pending_buffers;
static dispatch_semaphore_t pumpWake;
static void nvmtl_pump_buffers(){dispatch_semaphore_signal(pumpWake);}
static unsigned protSeq[2],protCalls[2];
static unsigned g_mark_conn=1, g_dev=1;
typedef unsigned io_connect_t, VkDevice;
static unsigned nvmtl_mark_conn(){return g_mark_conn;}
static void nvmtl_t4_reply(unsigned,uint64_t){}
static void nvXeLockWatch(unsigned){}
static unsigned nvXeTile4Reply(unsigned){return 0;}
static int g_fail_inject;
static bool rejectAll;
static int markFaults, verdictCalls;
static unsigned expectedToken,expectedSelector;
static dispatch_semaphore_t drainWait, retryDone;
static long observeDrain(dispatch_group_t group,dispatch_time_t until){
    dispatch_semaphore_signal(drainWait);
    return dispatch_group_wait(group,until);
}
// Observe the real timer after its callback has relinquished the credit.
static void observeRetry(dispatch_time_t when,dispatch_queue_t queue,dispatch_block_t block){
    dispatch_after(when,queue,^{
        block();
        dispatch_semaphore_signal(retryDone);
    });
}
#define dispatch_group_wait observeDrain
#define dispatch_after observeRetry
static int nvmtl_vk_surface_dirty_try(unsigned,unsigned){return 0;}
static void proc_selfname(char *nm,size_t n){strlcpy(nm,"WindowServer",n);}
#include <stdatomic.h>
#define IOConnectCallScalarMethod markStub
static IOReturn IOConnectCallScalarMethod(unsigned conn,unsigned sel,const uint64_t *in,
                                         unsigned len,uint64_t *out,unsigned *count){
    assert(conn==1);
    if(in[0]==608 && in[3]){
        unsigned i=in[3]==protSeq[0]?0:1;
        assert(sel==13 && in[1]==3 && in[3]==protSeq[i]);
        if(++protCalls[i]<=5)return kIOReturnNoMemory;
    }
    if(in[0]==605 && expectedToken && in[3]==expectedToken){
        assert(sel==expectedSelector && in[1]==3);
        ++verdictCalls;
    }
    if(in[0] && in[1]==3 && markFaults){--markFaults;return kIOReturnNoMemory;}
    if(rejectAll || (g_fail_inject && sel==13 && in[1]==1))return kIOReturnUnsupported;
    struct Args {unsigned scalarInputCount,scalarOutputCount;const uint64_t *scalarInput;uint64_t *scalarOutput;};
    Args args={len,*count,in,out}, *a=&args;
""" + n('if (sel == 2 && a->scalarInputCount == 4', '// Selector 3 (') + n(
        'if (sel == 13) {', 'if (sel == 11) {') + r"""
    return kIOReturnUnsupported;
}
"""
    code = (extra + v('static int nvmtl_write_capable(', 'uint32_t nvmtl_vk_surface_gpu_mark2(')
            + e('static void nvmtl_ws_release(', '// Commit, OUTSIDE')
            + d('static XeMTLTexture *nvmtl_prot_root(', '// nvmtl_prot_root remains')
            + d('static BOOL nvmtl_prot_live(', 'static BOOL nvmtl_prot_layout(')
            + v('int nvmtl_vk_protected_mark(', 'int nvmtl_vk_is_scanout_dim(')
            + e('static BOOL nvmtl_prot_mark_pending(', '// Called after successful GPU retirement')
            + e('static void nvmtl_prot_abort(', 'static void nvmtl_ws_mark_pending(')
            + e('static char nvmtl_failure_key;', 'static BOOL nvmtl_async_commit_on(')
            + e('static void nvmtl_ws_mark_pending(', '// The GPU has finished part index')
            + e('static NSArray *nvmtl_ws_part_landed(', '\nstatic void nvmtl_ws_mark_ready(')
            + e('static void nvmtl_ws_mark_ready(', '\nstatic void nvmtl_surface_finish_writes')
            + r'''
@interface TestEvent : NSObject
@property uint64_t signaledValue;
@end
@implementation TestEvent

@end
@implementation XeMTLCommandBuffer (AdmissionReplay)
- (void)admit {
''' + e('if (!self.error) nvmtl_ws_mark_pending(self);', 'BOOL flushAppSurf = NO;') + r'''
}
- (BOOL)nvmtlFinishExecution:(NSError*)error {
    assert(error); nvmtl_ws_mark_ready(self); return YES;
}
- (BOOL)advanceWait {
    XeMTLSubmissionPart *part=_parts[_nextPart];
''' + e('uint64_t have = ((uint64_t(*)(id,SEL))objc_msgSend)(part->waitEvent,', '// Ordered execution has retired') + r'''
        return NO;
    }
    return YES;
}
@end
''')
    return (h.replace('@@KERNEL@@', n('#define NV_XE_CCS_MAX')
                      + n('static IOReturn nvSurfMark(NVSurfOwner *,')
                      + n('static NVSurfResult nvSurfWaitReadyEx(unsigned,')
                      + n('static SInt64 gCntSurfMarks', '\nstatic bool nvSurfWaitReady(unsigned int id)'))
            .replace('@@LEGACY_DECL@@', '').replace('@@PLUGIN@@', code))


def display(n, m, d, v):
    return ("\n#undef dispatch_after\n#undef dispatch_group_wait\n" + SCAN + m('struct xg_drm_bo_scanout {', '#define XG_DRM_IOCTL_BO_SCANOUT')
            + m('struct xg_scan {', 'extern int (*xg_fd_map_ioctl)')
            + m('static void\nxg_scan_free(', 'static int\nxg_scan_add(')
            + m('static int\nxg_scan_del(', '\n/*') + m('int\nxg_scanout_bo_pin(', '\n/*')
            + 'static void closeDRM(void *key){' + m("{\t/* §37.14: the file's scanout", '\n}')
            + '}\n' + BRIDGE + r"""
struct thread_call {void (*run)(void*,void*);};
static thread_call *thread_call_allocate(void(*fn)(void*,void*),void*){return new thread_call{fn};}
static unsigned scheduled;
static void thread_call_enter_delayed(thread_call*,uint64_t){++scheduled;}
static void thread_call_enter(thread_call*){}
static void nanoseconds_to_absolutetime(uint64_t n,uint64_t *out){*out=n;}
using SInt32=int;
static int gIopXeFlip=1,gIopXeDefer=1;
""" + n('static unsigned int gXeFlipSlots,', 'static void nvXeFlipCacheClearAll()')
        + n('static IOSurface *gXeFlipFront,') + n('static IOSurface *gXeFlipUncertain;')
        + n('#define NV_PLANE_SURFLIVE_A') + n('#define NV_XE_FLIP_MAX_PAGES')
        + n('#define NV_XE_FLIP_QUEUE', 'static const OSSymbol *gXeFlipQuerySym')
        + n('static inline bool nvXeSurfLive(', 'static inline void nvXeSurfWrite')
        + n('static int gIopXeTile4 =') + n('static int gIopXeCcs =', 'static int nvXePlaneLayoutEnsure')
        + n('static bool nvSurfBindBacking(unsigned slot,', '// The surfaces flipped lately') + r"""
static void reg(unsigned sid,unsigned token,bool prot=false){
    exported(token);
    assert(!nvXeCcsRegister(sid,token,4096,3145728,512,&client,prot,&fMarks) && scan.accel_refs==1);
}
static bool matches(NVXeFlipMapping m,NVXeCcsImg ccs){
    bool useCcs=true; IOSurface *s=nullptr;
""" + n('const bool match = useCcs', 'if (match) {') + r"""
    return match;
}
// Keep the admission, map guard, handoff and HOME blocks. Sample LIVE once
// instead of polling hardware. Inject a worker failure just after promotion.
static bool failArm;
static unsigned attempts;
static bool attempt(NVXeCcsLease &lease,IOSurface *s,unsigned target,unsigned slot,bool home=false){
    NVXeCcsReaper ccsPinRel = {};
    NVXeMapGuard mapping;
    bool *kept=nullptr;
    if(home){
        if(!nvXeSurfLive(target))return false;
""" + n('if (IOLock *cl = nvXeCcsLock()) {\n                IOLockLock(cl);\n                gXeCcsUncertainTok', 'nvXeFlipCacheClearAll();') + r"""
        if(gXeFlipUncertain)gXeFlipUncertain->release();
        gXeFlipUncertain=nullptr;
        return true;
    }
    if(gXeFlipUncertain)return false;
""" + n('NVXeCcsImg ccs = {};', 'const bool ccsPitchOk') + n('const auto quarantine =', 'bool atomicArmed') + r"""
    ++attempts;
    if(failArm)return false;
    if(!nvXeSurfLive(target)){quarantine();return false;}
""" + n('if (IOLock *cl = nvXeCcsLock()) {\n        IOLockLock(cl);\n        gXeCcsPrevTok', 'nvXeFlipReleaseMapping(gXeHeldLive)') + r"""
    return true;
}
static bool syncFlip(IOSurface *s,unsigned target,bool home=false){
    NVXeCcsLease lease={};uint64_t cut;
    if(!home && !nvXeCcsCapture(s->id,&lease.ref,&cut))return false;
    return attempt(lease,s,target,0,home);
}
#define NV_XE_EARLY_RUN 3
#define event_t void*
static int gXeFlipUnsignaled,gXePresentActive,gXeFlipArmRun,gXeFlipRingRun,gIopXeEarly,gXeE2Halt;
static bool gXeFlipLastEarly;
static SInt64 gCntXeDeferSignals,gCntXeDeferDropped,gCntXeEarlyHazards,gCntXeEarlySignals;
static SInt64 gCntXeDeferArmed,gCntXeDeferQueued,gXeDeferQMaxDepth,gXeFlipUnsignaledSince;
static uint64_t gXeArmSeq,gXeE2LastQueue,gXeE2HoldUntil;
static void nvXeE2Hold(int,const char*){}
static void *nvAccelXeSnapTake(){return nullptr;}
static void nvAccelXeSnapFree(void*){}
static void _ZN18IOAccelDisplayPipe26signalTransactionInterruptEPv(void*,void*){}
static bool nvAccelXeFlipArm(NVXeCcsLease &lease,IOSurface *s,unsigned,unsigned,unsigned,bool,
    void(*)(void*),void*,void*,bool*,uint64_t){return attempt(lease,s,0x1000,0);}
""" + n('struct NVXeFlipSignal {', '\n#ifdef NMX_XEGFX\n// --- M3d implementation') + r"""
static void cancelPipe(){
""" + n('NVXeFlipPend retired[NV_XE_FLIP_QUEUE]', '\n    {\n        NVXeMapGuard mapping;') + r"""
}
static OSObject displayPipe;
static void enqueue(IOSurface *s){nvAccelXeFlipDeferQueue(&displayPipe,s,1024,768,4096);}
static void worker(){gXeFlipCall->run(nullptr,nullptr);}
static uint64_t nowNs;
static uint64_t nvmtl_prot_now(){return nowNs;}
struct nvk_image {
    unsigned ccs_sid,ccs_token,ccs_handle,ccs_registered;
    int ccs_drmfd;
    uint64_t protected_gen,ccs_generation;
    struct nvmtl_ccs_job *ccs_job;
    void *img;
    unsigned ccs_pitch,ccs_offset,ccs_aux_pitch;
};
#define dispatch_after(...) ((void)0)
""" + d('static NSMapTable *g_protRoots;', 'static uint64_t nvmtl_prot_now(')
        + d('static const uint64_t nvmtl_prot_window', 'static BOOL nvmtl_prot_reserved(uint32_t sid) {')
        + d('static BOOL nvmtl_prot_reserved(uint32_t sid) {', 'static uint64_t nvmtl_protection(') + r"""
#undef dispatch_after
static int unselectError,unscanErrors,calls,selectCalls,destroyed;
static int selectStub(unsigned conn,int sel,const uint64_t *in,unsigned len,void*,void*){
    if(sel==9){
        assert(conn==1 && len==6 && in[5]);
        return nvXeCcsRegister(in[0],in[1],in[2],in[3],in[4],&client,true,&fMarks);
    }
    assert(conn==1 && sel==10 && len==2);++selectCalls;
    return unselectError ? unselectError : nvXeCcsUnregister(in[0],in[1],&client);
}
struct nvmtl_xg_bo_scanout {unsigned h,t;uint64_t bytes;};
static int unscan(int fd,int,nvmtl_xg_bo_scanout *a){
    assert(fd==77 && !scan.accel_refs);
    ++calls;if(unscanErrors){--unscanErrors;return -1;}
    xg_drm_bo_scanout u={a->h,a->t,0};return xg_scan_del(&client,&u);
}
static auto p_drmIoctl=&unscan;
#define NVMTL_XG_BO_UNSCANOUT 0
static void nvmtl_vk_image_destroy(nvk_image *i){assert(!i->ccs_token);++destroyed;}
static void (^pending)(void);
static void tick(){assert(pending);auto f=pending;pending=nil;f();}
#define dispatch_async(q,...) (__VA_ARGS__)()
#define dispatch_after(t,q,...) do{assert(!pending);pending=(__VA_ARGS__);}while(0)
struct __IOSurface {bool inUse; int refs;unsigned sid;};
#define CFRetain(s) assert(++(s)->refs==1)
#define IOSurfaceGetID(s) ((s)->sid)
static __IOSurface backing;
static bool IOSurfaceIsInUse(__IOSurface *s){return s->inUse;}
#define CFRelease(s) assert(--(s)->refs==0)
#define close(fd) assert((fd)==77)
#undef IOConnectCallScalarMethod
#define IOConnectCallScalarMethod selectStub
""" + v('typedef struct nvmtl_ccs_job {', 'static int nvmtl_ccs_probe')
        + v('int nvmtl_vk_ccs_publish(', '// </wtl>') + r"""
#undef dispatch_async
#undef dispatch_after
#undef IOSurfaceGetID
#undef CFRetain
#undef CFRelease
#undef close
#undef IOConnectCallScalarMethod
static nvk_image reserve(unsigned sid,unsigned tok){
    exported(tok);(void)nvmtl_prot_table();
    g_protReservations[@(sid)]=@[@(tok),@(4194304)];
    g_protReservedBytes+=4194304;
    nvk_image img={sid,tok,1,0,77,tok};img.img=&gem;
    assert(nvmtl_ccs_reserve(&img,77));
    backing.sid=sid;img.ccs_pitch=4096;img.ccs_offset=3145728;img.ccs_aux_pitch=512;
    assert(!nvmtl_vk_ccs_publish(&img,&backing) && backing.refs==1 && scan.accel_refs==1);
    return img;
}
static void displayTests(){
    IOSurface a,b;a.id=11;b.id=12;gXeFlipSlots=3;
    for(int reverse=0;reverse<2;reverse++){
        reg(11,2+reverse);liveA=0x1000;assert(syncFlip(&a,liveA));
        if(reverse)closeDRM(&client);
        nvXeCcsDropClient(&client);
        if(!reverse)closeDRM(&client);
        assert(gem.pins && scan.drm_dead && scan.accel_refs==1 && xg_scanout_bo_pin(scan.token,1,1,77)==-ENOENT);
        nvXeCcsReapRetired();assert(gem.pins);
        liveA=0x2000;assert(syncFlip(&b,liveA) && gem.pins);
        liveA=0x3000;assert(syncFlip(&b,liveA) && !gem.pins && !gem.refs);
    }
    puts("PASS both close orders -> front/prev held -> second latch reaps");
    reg(11,4);gXeJoined=true;liveA=0x4000;liveB=0x3000;
    assert(!syncFlip(&a,0x4000) && gXeCcsUncertainTok==4);
    nvXeCcsDropClient(&client);closeDRM(&client);
    nowNs+=900*NSEC_PER_MSEC;nvXeCcsReapRetired();
    assert(gem.pins && !syncFlip(&b,0x4000,true));
    liveA=0x8000;liveB=0x9000;
    assert(syncFlip(&b,0x8000,true) && !gem.pins);gXeJoined=false;
    puts("PASS joined B late -> uncertain held -> HOME A+B reaps");
    reg(11,5); NVXeCcsImg first=gXeCcs[0];NVXeCcsRef stale={0,5,first.gen};
    NVXeFlipMapping saved={nullptr,nullptr,11,5,first.gen,first.bytes,true};
    gXeFlipCache[0]=saved;
    assert(matches(saved,first) && !nvXeCcsUnregister(11,5,&client) && !gXeFlipCache[0].valid);
    closeDRM(&client);
    reg(11,5); // Force numeric reuse even though the allocator refuses wrap.
    assert(first.gen!=gXeCcs[0].gen && !matches(saved,gXeCcs[0]));
    { NVXeCcsLease wrong={stale,false};assert(!wrong.begin(11,&first)); }
    assert(xg_scanout_bo_pin(5,0,0,stale.gen)!=0 && scan.accel_refs==1);
    assert(!nvXeCcsUnregister(11,5,&client));closeDRM(&client);
    puts("PASS recycled SID+token -> clear slot, reject stale lease and stale put");
    auto image=reserve(11,6);
    __weak XeMTLTexture *weak=nil;
    @autoreleasepool {
        XeMTLTexture *root=[XeMTLTexture new];weak=root;
        assert(nvmtl_prot_pin(root,1,NO,NO));
        nowNs+=700*NSEC_PER_MSEC;nvmtl_prot_pin(nil,0,NO,YES);
        assert(g_protPins[0]==root);
        assert(nvmtl_prot_pin(root,-1,YES,NO)); // nvmtl_prot_landed E:506
    }
    nowNs+=499*NSEC_PER_MSEC;nvmtl_prot_pin(nil,0,NO,YES);assert(weak!=nil);
    enqueue(&a);
    assert(gXeCcs[0].queued==1 && gXeFlipQ[gXeFlipQHead%4].image.token==6);
    nowNs+=2*NSEC_PER_MSEC;nvmtl_prot_pin(nil,0,NO,YES);assert(weak==nil);
    nvmtl_ccs_release(&image);
    assert(pending && gem.pins && !destroyed && nvmtl_prot_reserved(11));
    liveA=0x1000;worker();
    assert(!gXeCcs[0].queued && !gXeCcs[0].busy && gXeCcsFrontTok==6);
    tick();assert(pending && gem.pins);
    assert(syncFlip(&b,liveA,true));tick();
    assert(!pending && !gem.pins && destroyed==1 && !nvmtl_prot_reserved(11));
    assert(nvSurfWaitReadyEx(11,100,true,gSurfPendSeqNow)==kSurfFailed);
    puts("PASS queued at 499ms survives cache eviction at 501ms through latch and HOME");
    reg(11,7);enqueue(&a);
    assert(nvXeCcsRegister(11,8,4096,3145728,512,&client,false,&fMarks)==kIOReturnBusy);
    assert(nvXeCcsUnregister(11,7,&client)==kIOReturnBusy);
    unsigned before=attempts;
    nvXeCcsDropClient(&client);closeDRM(&client);
    assert(gem.pins && scan.accel_refs==1);
    worker();assert(!gem.pins && before==attempts);
    puts("PASS queued 7 cannot resolve replacement 8, retired worker rejects publication");
    reg(11,8);
    for(int i=0;i<5;i++)enqueue(&a);
    assert(gXeCcs[0].queued==4 && a.refs==5 && displayPipe.refs==5);
    cancelPipe();worker();
    assert(!gXeCcs[0].queued && a.refs==1 && displayPipe.refs==1);
    puts("PASS overflow and pipe cancellation return all references");
    enqueue(&a);++gXeFlipEpoch;worker();
    assert(!gXeCcs[0].queued && !gXeCcs[0].busy && before==attempts);
    enqueue(&a);failArm=true;worker();failArm=false;
    assert(!gXeCcs[0].queued && !gXeCcs[0].busy && before+1==attempts);
    assert(!nvXeCcsUnregister(11,8,&client));closeDRM(&client);
    puts("PASS stale epoch and post-promotion failure balance queued and busy");
    image=reserve(13,9);calls=selectCalls=0;unscanErrors=3;
    nvmtl_ccs_release(&image);nvmtl_ccs_release(&image);
    tick();tick();
    assert(calls==3 && selectCalls==1 && pending && g_protReservedBytes==4194304 && gem.pins && !scan.accel_refs);
    ++g_mark_conn;tick();assert(calls==3 && pending && gem.pins);--g_mark_conn;
    tick();assert(calls==4 && selectCalls==1 && !pending && !gem.pins && !g_protReservedBytes);
    puts("PASS UNSCANOUT x3 -> changed connection blocked -> same connection confirms budget");
    image=reserve(13,10);unselectError=kIOReturnNotFound;
    nvmtl_ccs_release(&image);tick();assert(pending && gem.pins && calls==4);
    unselectError=0;tick();assert(!pending && calls==5 && !gem.pins && !g_protReservedBytes);
    nvmtl_ccs_release(&image);assert(!pending && calls==5);
    puts("PASS missing selector receipt cannot retire budget, stale callback ignored");
    reg(14,11);failPinDrop=true;
    assert(nvXeCcsUnregister(14,11,&client)==kIOReturnNoMemory);
    assert(scheduled && gXeCcs[0].dropping && scan.accel_refs==1);
    gXeCcsRetry->run(nullptr,nullptr);assert(scan.accel_refs==1);
    failPinDrop=false;gXeCcsRetry->run(nullptr,nullptr);
    assert(!scan.accel_refs && gXeCcs[0].acked && !nvXeCcsUnregister(14,11,&client));
    closeDRM(&client);assert(!gem.pins);
    puts("PASS persistent pin return failure -> autonomous retry and explicit acknowledgement");
    reg(14,12);loseReply=true;closeDRM(&client);
    assert(nvXeCcsUnregister(14,12,&client)==kIOReturnNoMemory && !gem.pins);
    loseReply=false;nvXeCcsDropClient(&client);gXeCcsRetry->run(nullptr,nullptr);
    assert(!gXeCcs[0].sid && !scan.accel_refs && !gem.refs);
    puts("PASS lost final put reply after DRM close -> idempotent receipt");
    exported(13);failPhys=failPinDrop=true;
    assert(nvXeCcsRegister(14,13,4096,3145728,512,&client,false,&fMarks)==kIOReturnNoMemory);
    closeDRM(&client);assert(gem.pins && scan.accel_refs==1);
    failPhys=failPinDrop=false;gXeCcsRetry->run(nullptr,nullptr);
    assert(!gem.pins && !scan.accel_refs && !gXeCcs[0].sid);
    puts("PASS registration rollback uses the same durable put");
    image=reserve(11,14);backing.inUse=true;selectCalls=0;
    nvmtl_ccs_release(&image);tick();
    assert(pending && !selectCalls && backing.refs && gem.pins);
    enqueue(&a);backing.inUse=false;tick();
    assert(pending && selectCalls==1 && gXeCcs[0].queued==1 && gem.pins);
    cancelPipe();worker();tick();
    assert(!gem.pins && !backing.refs && !g_protReservedBytes && !pending);
    puts("PASS producer use spans eviction before enqueue, cancellation releases the export");
    NVSurfOwner closed={};nvSurfClose(&closed);
    assert(nvXeCcsRegister(11,15,4096,3145728,512,&client,false,&closed)==kIOReturnNotOpen);
    puts("PASS owner closed before registration cannot acquire a pin");
    nvk_image jobs[33]={};
    for(int i=0;i<32;i++)assert(nvmtl_ccs_reserve(&jobs[i],77));
    assert(!nvmtl_ccs_reserve(&jobs[32],77));
    for(int i=0;i<32;i++)nvmtl_ccs_return(jobs[i].ccs_job);
    puts("PASS retirement slots bounded before BO export");
}
""")


MARK_TEST = r"""
static BOOL land(XeMTLCommandBuffer *cb){
    NSMutableArray *settled=[NSMutableArray new];
    assert(!nvmtl_ws_part_landed(cb,0,settled).count);
    return nvmtl_ws_publish_settled(settled,cb);
}
static XeMTLCommandBuffer *privateCommit(unsigned sid,XeMTLTexture *shared=nil){
    XeMTLCommandBuffer *cb=[XeMTLCommandBuffer new];
    XeMTLSubmissionPart *part=[XeMTLSubmissionPart new];
    XeMTLTexture *t=shared ?: [XeMTLTexture new];
    if(!shared)t->_surf=(void*)(uintptr_t)sid;
    part->surfaces=[NSMutableArray arrayWithObject:t];
    cb->_parts=[NSMutableArray arrayWithObject:part];
    nvmtl_ws_mark_pending(cb);
    assert(!cb->_submissionFailed);
    return cb;
}
static void alternatingTests(){
    auto texture=[XeMTLTexture new];texture->_surf=(void*)(uintptr_t)604;
    drainWait=dispatch_semaphore_create(0);
    auto admitted=dispatch_semaphore_create(0);
    auto current=privateCommit(604,texture);
    readbacks=0;
    for(int i=1;i<96;++i){
        __block XeMTLCommandBuffer *next=nil;
        const bool full=(i%8)==0;
        if(full){
            // A ninth commit waits while the eighth still owns the pages.
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{
                next=privateCommit(604,texture);
                dispatch_semaphore_signal(admitted);
            });
            assert(!dispatch_semaphore_wait(drainWait,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC)));
            assert(dispatch_semaphore_wait(admitted,DISPATCH_TIME_NOW)!=0);
        }else next=privateCommit(604,texture);
        assert(pending_count(604)==(full?8:i%8+1));
        auto other=commit(606,NO);
        assert(!other->_submissionFailed && pending_count(606)==1 && land(other));
        nvmtl_ws_mark_ready(other);
        assert(!pending_count(606));
        assert(land(current));nvmtl_ws_mark_ready(current);
        if(full){
            assert(!dispatch_semaphore_wait(admitted,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC)));
            assert(pending_count(604)==1);
        }
        assert(readbacks==i/8);
        current=next;
    }
    assert(land(current));nvmtl_ws_mark_ready(current);
    assert(readbacks==12 && !pending_count(604) && nvSurfPageoffReady(604));
    puts("PASS 96 alternating writes: 8 marks max, 12 copies, unrelated SID admits during drain");
}
static void retryTests(){
    retryDone=dispatch_semaphore_create(0);
    auto cb=privateCommit(605);
    auto holds=(XeMTLSurfaceHolds*)objc_getAssociatedObject(cb,nvmtl_ws_marks_key);
    uint64_t mark=[holds->seqs[@605] unsignedLongLongValue],cut=gSurfPendSeqNow;
    assert((unsigned)mark && (mark>>32));
    markFaults=5;readbackError=-1;
    NSMutableArray *batch=[NSMutableArray new];
    assert(!nvmtl_ws_part_landed(cb,0,batch).count && batch.count==1);
    expectedSelector=mark>>32;expectedToken=(unsigned)mark;
    assert(!nvmtl_ws_publish_settled(batch,cb));
    cb->_submissionFailed=YES;nvmtl_ws_mark_ready(cb);
    readbackError=0;
    assert(!dispatch_semaphore_wait(retryDone,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC)));
    assert(verdictCalls==6 && !markFaults && !pending_count(605));
    expectedToken=0;
    assert(nvSurfWaitReadyEx(605,100,true,cut)==kSurfFailed && !nvSurfPageoffReady(605));
    auto good=privateCommit(605);
    assert(land(good));nvmtl_ws_mark_ready(good);
    assert(!pending_count(605) && nvSurfPageoffReady(605));
    assert(nvSurfWaitReadyEx(605,100,true,cut)==kSurfFailed);
    puts("PASS FAILED survives 5 NoMemory replies, sixth ack drains token, exact rewrite restores READY");
}
static void admissionTests(){
    auto event=[TestEvent new];
    auto consumer=[XeMTLCommandBuffer new],producer=[XeMTLCommandBuffer new];
    auto wait=[XeMTLSubmissionPart new],signal=[XeMTLSubmissionPart new];
    auto t=[XeMTLTexture new];t->_surf=(void*)(uintptr_t)607;
    wait->surfaces=signal->surfaces=[NSMutableArray arrayWithObject:t];
    wait->waitEvent=signal->signalEvent=event;wait->value=signal->value=9;
    consumer->_parts=[NSMutableArray arrayWithObject:wait];
    producer->_parts=[NSMutableArray arrayWithObject:signal];
    auto qa=dispatch_queue_create("consumer",DISPATCH_QUEUE_SERIAL);
    auto qb=dispatch_queue_create("producer",DISPATCH_QUEUE_SERIAL);
    pumpWake=dispatch_semaphore_create(0);
    drainWait=dispatch_semaphore_create(0);
    dispatch_sync(qa,^{[consumer admit];assert(!consumer.error && ![consumer advanceWait]);});
    XeMTLCommandBuffer *others[7];
    for(auto &cb:others)cb=privateCommit(607,t);
    assert(pending_count(607)==8 && !nvmtl_failed_target(event,9,NO));
    dispatch_sync(qb,^{[producer admit];});
    assert(!dispatch_semaphore_wait(drainWait,DISPATCH_TIME_NOW));
    assert(producer.error && !producer->_protAssociated && !producer->_protPending);
    assert(nvmtl_failed_target(event,9,NO) && ![event signaledValue]);
    assert(!dispatch_semaphore_wait(pumpWake,DISPATCH_TIME_NOW));
    nvmtl_ws_mark_ready(producer);
    for(auto cb:others){assert(land(cb));nvmtl_ws_mark_ready(cb);}
    assert(pending_count(607)==8);
    dispatch_sync(qa,^{assert([consumer advanceWait] && consumer.error);});
    assert(!pending_count(607) && !nvmtl_ws_drains[@607] && !nvmtl_ws_total);
    assert(nvSurfWaitReadyEx(607,100,true,gSurfPendSeqNow)==kSurfFailed);
    puts("PASS ninth ordinary producer times out -> failed event wakes consumer and drains eight marks");
}
static void splitEventTests(){
    auto event=[TestEvent new];
    auto makeCB=[&](unsigned sid,uint64_t value,bool signal){
        auto cb=[XeMTLCommandBuffer new];
        auto part=[XeMTLSubmissionPart new];
        auto t=[XeMTLTexture new];t->_surf=(void*)(uintptr_t)sid;
        part->surfaces=[NSMutableArray arrayWithObject:t];
        if(signal)part->signalEvent=event;else part->waitEvent=event;
        part->value=value;
        cb->_parts=[NSMutableArray arrayWithObject:part];
        return cb;
    };
    auto low=makeCB(612,8,true),high=makeCB(613,9,true);
    auto w8=makeCB(614,8,false),w9=makeCB(615,9,false);
    auto qa=dispatch_queue_create("signal8",DISPATCH_QUEUE_SERIAL);
    auto qb=dispatch_queue_create("signal9",DISPATCH_QUEUE_SERIAL);
    dispatch_sync(qa,^{[low admit];assert(!low.error);});
    nvmtl_pending_buffers=[NSMutableArray arrayWithObject:low];
    [w8 admit];[w9 admit];
    assert(!w8.error && !w9.error && ![w8 advanceWait] && ![w9 advanceWait]);
    XeMTLCommandBuffer *others[8];
    for(auto &cb:others)cb=privateCommit(613);
    drainWait=dispatch_semaphore_create(0);
    pumpWake=dispatch_semaphore_create(0);
    dispatch_sync(qb,^{[high admit];});
    assert(high.error && high->_admissionFailed && !dispatch_semaphore_wait(drainWait,DISPATCH_TIME_NOW));
    assert(!dispatch_semaphore_wait(pumpWake,DISPATCH_TIME_NOW));
    nvmtl_ws_mark_ready(high);
    for(auto cb:others){assert(land(cb));nvmtl_ws_mark_ready(cb);}
    assert(![w8 advanceWait] && !w8.error && pending_count(614)==1);
    assert([w9 advanceWait] && w9.error && !pending_count(615));
    // A duplicate failure cannot displace 9 or override the live producer of 8.
    assert(nvmtl_failed_target(event,8,YES) && nvmtl_failed_target(event,9,NO));
    assert(![w8 advanceWait] && !w8.error);
    dispatch_sync(qa,^{assert(land(low));nvmtl_ws_mark_ready(low);event.signaledValue=8;});
    nvmtl_pending_buffers=nil;
    assert([w8 advanceWait] && !w8.error && event.signaledValue==8 && land(w8));
    nvmtl_ws_mark_ready(w8);
    assert(!nvmtl_failed_target(event,8,NO) && nvmtl_failed_target(event,9,NO));
    event.signaledValue=9;
    assert(!nvmtl_failed_target(event,9,NO) && !objc_getAssociatedObject(event,&nvmtl_failure_key));
    assert(!pending_count(612) && !pending_count(613) && !pending_count(614) && !nvmtl_ws_total);
    puts("PASS signal 9 timeout fails wait 9 only, in-flight signal 8 completes wait 8 and drains marks");
}
static void protectedAbortTests(){
    retryDone=dispatch_semaphore_create(0);
    auto root=[XeMTLTexture new];root->_surf=(void*)(uintptr_t)608;
    root->_protLock=[NSObject new];root->_protContentValid=root->_protCcs=YES;
    root->_i.ccs_sid=608;root->_i.ccs_registered=root->_i.ccs_token=1;
    root->_protGen=root->_i.protected_gen=42;
    assert(nvmtl_prot_root(root)==root);
    XeMTLCommandBuffer *writers[2];
    for(unsigned i=0;i<2;i++){
        auto part=[XeMTLSubmissionPart new];part->commands.cb=(void*)1;
        part->surfaces=[NSMutableArray arrayWithObject:root];
        writers[i]=[XeMTLCommandBuffer new];
        writers[i]->_parts=[NSMutableArray arrayWithObject:part];
        nvmtl_ws_mark_pending(writers[i]);
        protSeq[i]=[writers[i]->_protPending[@608][2] unsignedIntValue];
        assert(protSeq[i]);
    }
    assert(protSeq[0]!=protSeq[1] && pending_count(608)==2 && root->_protWriters==2);
    for(auto cb:writers)nvmtl_prot_abort(cb);
    for(int i=0;i<2;i++)
        assert(!dispatch_semaphore_wait(retryDone,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC)));
    assert(protCalls[0]==6 && protCalls[1]==6 && !pending_count(608) && !nvmtl_ws_total);
    for(auto cb:writers)assert(!cb->_protPending.count);
    assert(root->_protFailed && !root->_protWriters && !root->_protIsolated);
    assert(nvSurfWaitReadyEx(608,100,true,gSurfPendSeqNow)==kSurfFailed);
    puts("PASS two protected aborts each retain FAILED through five NoMemory replies and drain on sixth");
}
static void reuseTests(){
    auto old=reserve(701,801);
    const uint64_t gen=gXeCcs[0].gen;
    assert(gXeCcs[0].sid==701 && nvSurfPageoffReady(701));
    nvmtl_ccs_release(&old);
    auto fresh=reserve(702,802);
    assert(gXeCcs[0].sid==702 && gXeCcs[0].gen!=gen);
    assert(nvSurfWaitReadyEx(701,100,true,~0ull)==kSurfFailed && !nvSurfPageoffReady(701));
    assert(nvSurfWaitReadyEx(701,100,true,~0ull,gen)==kSurfFailed);
    assert(nvSurfPageoffReady(702) && nvSurfPageoffReady(385));
    auto rewrite=privateCommit(701);
    assert(land(rewrite));nvmtl_ws_mark_ready(rewrite);
    assert(nvSurfPageoffReady(701) && nvSurfWaitReadyEx(701,100,true,~0ull,gen)==kSurfFailed);
    nvmtl_ccs_release(&fresh);
    puts("PASS 701 retired, 702 reuses slot: SID-only and page-off reject 701, 702 and 385 unaffected");
}
static void publicationTests(){
    // Signal while the production reader still holds the pending lock.
    // The sender cannot transition until the condition wait has released it.
    auto blocked=privateCommit(603);
    enteredWait=dispatch_semaphore_create(0);
    dispatch_semaphore_t woke=dispatch_semaphore_create(0);
    __block NVSurfResult verdict=kSurfReady;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{
        observePageoff=true;
        verdict=nvSurfWaitReadyEx(603,5000000,true,~0ull,0,true);
        observePageoff=false;
        dispatch_semaphore_signal(woke);
    });
    assert(!dispatch_semaphore_wait(enteredWait,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC)));
    NSMutableArray *batch=[NSMutableArray new];
    assert(!nvmtl_ws_part_landed(blocked,0,batch).count && batch.count==1);
    assert(!dispatch_semaphore_wait(woke,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC)));
    assert(verdict==kSurfFailed && pending_count(603)==1);
    assert(nvSurfWaitReadyEx(603,100,true,gSurfPendSeqNow)==kSurfTimeout);
    assert(nvmtl_ws_publish_settled(batch,blocked) && !pending_count(603));
    nvmtl_ws_mark_ready(blocked);
    assert(nvSurfWaitReadyEx(603,100,true,gSurfPendSeqNow)==kSurfReady);
    puts("PASS blocked page-off wakes before publication without releasing the reader barrier");
    for(int early=0;early<2;early++){
        earlyOrdering=early;
        unsigned sid=600+early;
        auto cb=privateCommit(sid);
        auto holds=(XeMTLSurfaceHolds*)objc_getAssociatedObject(cb,nvmtl_ws_marks_key);
        uint64_t mark=[holds->seqs[@(sid)] unsignedLongLongValue];
        uint64_t cut=gSurfPendSeqNow;
        // A premature success cannot remove a two-phase admission.
        assert(!nvmtl_vk_write_finish(sid,mark,0) && pending_count(sid)==1);
        NSMutableArray *settled=[NSMutableArray new];
        assert(!nvmtl_ws_part_landed(cb,0,settled).count && settled.count==1);
        assert(!nvSurfPageoffReady(sid) && pending_count(sid)==1);
        assert(nvSurfWaitReadyEx(sid,100,true,cut)==kSurfTimeout);
        readbackError=-1;readbacks=0;
        assert(!nvmtl_ws_publish_settled(settled,cb) && readbacks==1);
        cb->_submissionFailed=YES;nvmtl_ws_mark_ready(cb);
        assert(!pending_count(sid) && nvSurfWaitReadyEx(sid,100,true,cut)==kSurfFailed);
        readbackError=0;auto retry=privateCommit(sid);
        assert(land(retry) && readbacks==2);nvmtl_ws_mark_ready(retry);
        assert(!pending_count(sid) && nvSurfWaitReadyEx(sid,100,true,gSurfPendSeqNow)==kSurfReady);
        assert(nvSurfWaitReadyEx(sid,100,true,cut)==kSurfFailed);
    }
    puts("PASS copy readback fails in both orderings: pending through lock, FAILED after, exact retry READY");
    auto a=privateCommit(602),b=privateCommit(602);
    readbacks=0;
    assert(land(a) && !readbacks && pending_count(602)==2);
    nvmtl_ws_mark_ready(a);
    readbackError=-1;assert(!land(b) && readbacks==1);readbackError=0;
    assert(!pending_count(602) && nvSurfWaitReadyEx(602,100,true,gSurfPendSeqNow)==kSurfFailed);
    nvmtl_ws_mark_ready(b);
    puts("PASS overlapping deferred copies retain both marks through publication failure");
    for(int reverse=0;reverse<2;reverse++){
        unsigned sid=610+reverse;uint64_t in[]={sid,1,0},out=0;unsigned count=1;
        XeMTLCommandBuffer *cb=nil;
        if(!reverse)cb=commit(sid,NO);
        assert(!markStub(1,2,in,3,&out,&count));
        if(reverse)cb=commit(sid,NO);
        assert(pending_count(sid)==2 && land(cb));nvmtl_ws_mark_ready(cb);
        assert(pending_count(sid)==1);
        in[1]=0;assert(!markStub(1,2,in,3,&out,&count));
        uint64_t cut=gSurfPendSeqNow;
        assert(!pending_count(sid) && nvSurfWaitReadyEx(sid,100,true,cut)==kSurfFailed);
        auto retry=commit(sid,NO);assert(land(retry));nvmtl_ws_mark_ready(retry);
        assert(nvSurfWaitReadyEx(sid,100,true,gSurfPendSeqNow)==kSurfReady);
        assert(nvSurfWaitReadyEx(sid,100,true,cut)==kSurfFailed);
    }
    puts("PASS actual three-input selector 2 clear after numbered success fails closed in both admission orders");
}
static void retirementTests(){
    unsigned failures=gSurfFailureCount,victim=gSurfVictim;
    uint64_t floor=gSurfRetiredBefore,oldGen=0;
    for(unsigned sid=1;sid<=256;sid++){
        auto img=reserve(sid,100+sid);
        uint64_t gen=gXeCcs[0].gen;
        unsigned token=0;
        assert(!nvSurfMark(&fMarks,sid,1,0,false,&token));
        assert(!nvSurfMark(&fMarks,sid,0,token,false,nullptr));
        uint64_t cut=gSurfPendSeqNow;
        assert(nvSurfWaitReadyEx(sid,100,true,cut,gen)==kSurfReady);
        nvmtl_ccs_release(&img);
        assert(!pending && !gem.pins && !backing.refs && !g_protReservedBytes && !gXeCcs[0].sid);
        assert(nvSurfWaitReadyEx(sid,100,true,cut,gen)==kSurfFailed);
        assert(gSurfPendSeqNow==cut && gSurfFailureCount==failures && gSurfVictim==victim && gSurfRetiredBefore==floor);
        if(sid==1)oldGen=gen;
        if(sid==129 || sid==256)for(unsigned other=385;other<513;other++){
            assert(!gSurfProofAfter[other%128]);
            assert(nvSurfWaitReadyEx(other,100,true,cut)==kSurfReady);
        }
    }
    puts("PASS 256 complete private retirements: SID 385 and all 128 unrelated buckets unaffected");
    auto img=reserve(1,400);uint64_t gen=gXeCcs[0].gen;
    assert(oldGen!=gen);
    nvSurfRetireBacking(0,1,oldGen,true);
    assert(nvSurfWaitReadyEx(1,100,true,gSurfPendSeqNow,oldGen)==kSurfFailed);
    assert(nvSurfWaitReadyEx(1,100,true,gSurfPendSeqNow,gen)==kSurfReady);
    nvmtl_ccs_release(&img);assert(!gem.pins && !g_protReservedBytes);
    puts("PASS stale backing retirement cannot invalidate a new generation of the same SID");
}
int main(){@autoreleasepool {
    nvSurfLock();displayTests();retirementTests();publicationTests();
    alternatingTests();reuseTests();retryTests();admissionTests();splitEventTests();protectedAbortTests();
    auto l=commit(21,YES),r=commit(21,NO);
    assert(pending_count(21)==2);
    auto held=(XeMTLSurfaceHolds*)objc_getAssociatedObject(l,nvmtl_ws_marks_key);
    assert(([held->seqs[@21] unsignedLongLongValue]>>32)==2);
    assert(land(l));nvmtl_ws_mark_ready(l);nvmtl_ws_mark_ready(l);
    assert(pending_count(21)==1);
    r->_submissionFailed=YES;nvmtl_ws_mark_ready(r);
    assert(!pending_count(21) && nvSurfWaitReadyEx(21,100,true,gSurfPendSeqNow)==kSurfFailed);
    puts("PASS D mixed legacy-first + duplicate release -> numbered failure rejected");
    auto first=commit(22,NO),last=commit(22,YES);
    assert(pending_count(22)==2);assert(land(first));nvmtl_ws_mark_ready(first);
    assert(nvSurfWaitReadyEx(22,100,true,gSurfPendSeqNow)==kSurfTimeout);
    last->_submissionFailed=YES;nvmtl_ws_mark_ready(last);
    uint64_t failed=gSurfPendSeqNow;
    assert(!pending_count(22) && nvSurfWaitReadyEx(22,100,true,failed)==kSurfFailed);
    nvmtl_ws_mark_ready(last);
    auto retry=commit(22,NO);
    assert(nvSurfWaitReadyEx(22,100,true,gSurfPendSeqNow)!=kSurfReady);
    assert(land(retry));nvmtl_ws_mark_ready(retry);
    assert(nvSurfWaitReadyEx(22,100,true,failed)==kSurfFailed);
    assert(nvSurfWaitReadyEx(22,100,true,gSurfPendSeqNow)==kSurfReady);
    puts("PASS last compatibility failure -> FAILED until exact success");
    auto one=commit(25,YES), two=commit(25,YES);
    assert(pending_count(25)==2);
    assert(!nvSurfMark(&fMarks,25,0,0,false,nullptr) && pending_count(25)==2);
    two->_submissionFailed=YES;nvmtl_ws_mark_ready(two);assert(land(one));nvmtl_ws_mark_ready(one);
    assert(!pending_count(25) && nvSurfWaitReadyEx(25,100,true,gSurfPendSeqNow)==kSurfFailed);
    puts("PASS two compatibility writes have independent tokens, wildcard cannot clear either");
    auto delayed=commit(27,YES);delayed->_submissionFailed=YES;markFaults=2;
    nvmtl_ws_mark_ready(delayed);
    assert(!pending_count(27) && !markFaults && nvSurfWaitReadyEx(27,100,true,gSurfPendSeqNow)==kSurfFailed);
    puts("PASS transient failure delivery faults preserve the original verdict");
    rejectAll=true; auto refused=commit(26,YES);rejectAll=false;
    assert(refused->_submissionFailed && !pending_count(26));nvmtl_ws_mark_ready(refused);
    puts("PASS no failure-capable route -> admission refused");
    auto x=commit(23,NO);uint64_t cut=gSurfPendSeqNow;auto y=commit(23,NO);
    assert(land(y));nvmtl_ws_mark_ready(y);assert(nvSurfWaitReadyEx(23,100,true,cut)==kSurfTimeout);
    x->_submissionFailed=YES;nvmtl_ws_mark_ready(x);
    assert(nvSurfWaitReadyEx(23,100,true,cut)==kSurfFailed);
    assert(nvSurfWaitReadyEx(23,100,true,gSurfPendSeqNow)==kSurfReady);
    puts("PASS C numbered out of order -> old cutoff FAILED, retry READY");
    NVSurfOwner a={},b={};unsigned old=0,fresh=0;
    assert(!nvSurfMark(&a,24,1,0,false,&old));cut=gSurfPendSeqNow;nvSurfClose(&a);
    assert(!nvSurfMark(&b,24,1,0,false,&fresh));
    assert(nvSurfMark(&a,24,0,old,false,nullptr)==kIOReturnNotOpen);
    assert(nvSurfMark(&b,24,0,old,false,nullptr)==kIOReturnNotFound);
    assert(pending_count(24)==1 && !nvSurfMark(&b,24,0,fresh,false,nullptr));
    assert(nvSurfWaitReadyEx(24,100,true,cut)==kSurfFailed);
    puts("PASS B owner close + SID reuse -> stale numbered release refused");
}}
"""


def address_pages(v):
    return r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define NVMTL_NBUF 32
#define NVMTL_NTEX 128
typedef struct { void *buf, *map; size_t size; } nvk_buffer;
typedef struct { void *buffer; size_t offset, range; } VkDescriptorBufferInfo;
typedef struct { int kind; void *h; size_t size; } nvmtl_slot;
typedef struct {
    nvmtl_slot s[2][NVMTL_NBUF + NVMTL_NTEX];
    uint64_t addr_buf[2][NVMTL_NBUF];
    unsigned tex_hi[2];
} nvmtl_bindtable;
""" + v('#define NVMTL_TABLES_PER_PAGE', '#define NVMTL_KEEP ') + r"""
typedef struct { nvmtl_address_page *address_pages; unsigned address_count; nvmtl_bindtable *table; } nvk_cmdbuf;
static int full, reject, g_v20_addr_fast;
static nvk_buffer g_dummyBuf;
static nvmtl_address_page *retired;
#define nvmtl_mem_tier_full() full
#define nvmtl_sampled_kind(k) (k)
#define nvmtl_bindtable_ensure_addr(t) ((void)0)
#define nvlog(...) ((void)0)
static uint64_t nvmtl_vk_buffer_address(nvk_buffer *b) { return (uintptr_t)b->map; }
static int nvmtl_vk_buffer_create(size_t bytes, int host, nvk_buffer *b) {
    assert(host);
    if (reject) return -1;
    b->size = bytes;
    b->map = b->buf = malloc(bytes);
    return !b->map;
}
static void nvmtl_vk_buffer_destroy(nvk_buffer *b) { free(b->map); }
static nvmtl_address_page *nvmtl_keep_page_pop(void) {
    nvmtl_address_page *p = retired;
    if (p) retired = p->next;
    return p;
}
""" + v('static int nvmtl_address_snapshot(nvk_cmdbuf *c,', 'static void nvmtl_spirv_retarget_set(') + r"""
static void fill(nvk_cmdbuf *c, unsigned slots, unsigned old) {
    for (unsigned i=0; i<slots; ++i) {
        VkDescriptorBufferInfo info;
        c->table->addr_buf[0][0] = 1000+i;
        assert(!nvmtl_address_snapshot(c,0,&info));
        nvk_buffer *b = &c->address_pages->buffer;
        assert(b->size == slots*NVMTL_TABLE_BYTES && b->buf == info.buffer);
        assert(info.offset == i*NVMTL_TABLE_BYTES && info.offset+info.range <= b->size);
        uint64_t *table = (uint64_t *)((char *)b->map + info.offset);
        assert(table[0] == 1000+i && table[NVMTL_NBUF] == (uintptr_t)table);
        assert(table[2*NVMTL_NBUF] == old);
    }
}
int main(void) {
    nvmtl_bindtable table = {0};
    table.tex_hi[0] = 1;
    table.s[0][NVMTL_NBUF] = (nvmtl_slot){1, &table, 73};
    nvk_cmdbuf c = {.table=&table};
    fill(&c,16,73);
    reject = 1;
    VkDescriptorBufferInfo info;
    assert(nvmtl_address_snapshot(&c,0,&info) && c.address_count == 16);
    reject = 0;
    fill(&c,256,73);
    retired = c.address_pages;
    c = (nvk_cmdbuf){.table=&table};
    table.tex_hi[0] = 0;
    fill(&c,256,0);
    fill(&c,16,0);
    assert(g_v20_addr_fast == 272 && !retired);
    full = 1;
    nvk_cmdbuf ws = {.table=&table};
    fill(&ws,256,0);
    ws.address_pages->next = c.address_pages;
    while (ws.address_pages) {
        nvmtl_address_page *p = ws.address_pages;
        ws.address_pages = p->next;
        nvmtl_vk_buffer_destroy(&p->buffer);
        free(p);
    }
    puts("PASS address table rollover, failed growth, reverse reuse and stale texture tail");
}
"""


def main():
    if not os.environ.get('FLMH_CANARY_PINS'):
        print("SKIP resource contract (set FLMH_CANARY_PINS for offline replay)")
        return
    with tempfile.TemporaryDirectory(prefix='resource-contract-') as tmp:
        t = Path(tmp)
        os.environ.update(GIT_ALLOW_PROTOCOL='file', GIT_NO_LAZY_FETCH='1',
                          CLANG_MODULE_CACHE_PATH=str(t / 'modules'))
        replay(t)
        p = t / 'plugin/plugin'
        i = t / 'core/gpu/xkpi/src/i915'
        n = source(t / 'core/kexts/NVRM/accel/nvrm-accel.cpp')
        m = source(i / 'xg_i915_map.c')
        e = source(p / 'NVMTLEventSync.m')
        d = source(p / 'XeMTLDevice.m')
        v = source(p / 'nvmtl_vk.c')
        output = run(t, 'rw', rw_and_witness(i / 'xg_surf_rw.h', v))
        output += run(t, 'addresses', address_pages(v))
        code = marks(n, e, v, source(p / 'NVMTLObjects.m'), d) + display(n, m, d, v) + MARK_TEST
        output += run(t, 'display', code, True)
        print(*output, sep='\n')
        if len(output) != 37 or not all(s.startswith('PASS ') for s in output):
            raise RuntimeError('incomplete resource contract run')
        print(f'PASS={len(output)}')


if __name__ == '__main__':
    main()
