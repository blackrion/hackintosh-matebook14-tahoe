"""Compile the Slice 47 selector, callback and publisher against a 25G342 lock model."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / "subsystems/display-kms/patches/slices/47-iosurface-app-write-sync.patch").read_text()
ADDED = "\n".join(s[1:] for s in PATCH.splitlines() if s.startswith("+") and not s.startswith("+++"))
CORE = ADDED.split("// App Write Sync,", 1)[1].split("// End App Write Sync")[0].split("\n", 1)[1]
APP = ADDED[ADDED.index("static int nvmtl_app_available(void);"):ADDED.index("// End ordinary app writes")]
VK = ADDED[ADDED.index("static _Atomic int nvmtl_app_disabled"):ADDED.index("// End selector 22")]


def contracts():
    assert "IOSurfaceLock(" not in ADDED
    assert "nvmtl_surface_sync(" not in APP.split("static int nvmtl_app_publish")[1]
    assert "nvmtl_app_abort(self)" in PATCH.split("nvmtlFinishExecution:(NSError *)error")[1].split("@@")[0]
    assert "if (!result && appWrite) result = nvmtl_app_publish(part);" in ADDED
    assert "if (!appWrite) for" in ADDED and "nvmtl_app_mark_pending(self)" in ADDED
    assert PATCH.index("nvmtl_app_mark_pending(self)") < PATCH.index("_commitMarking = NO")
    assert "fOwnerTask = owningTask" in ADDED and "task_deallocate(fOwnerTask)" in ADDED
    assert ADDED.count("nvXeAppRetire(&fApp, 0)") == 2
    assert "clientClose() APPLE_KEXT_OVERRIDE { nvXeAppRetire" in ADDED
    assert "lookupSurface" not in CORE and "retainSurfaceClient" in CORE
    assert "gXePo" not in CORE and "nvXePoControl" not in CORE
    assert [s.strip() for s in ADDED.splitlines() if "sel ==" in s] == [
        "if (sel == 22) return nvXeAppSyncSelector(&fApp, fOwnerTask, a);"]
    removed = [s for s in PATCH.splitlines() if s.startswith("-") and not s.startswith("---")]
    assert all("clientClose()" in s or "nvmtl_ws_part_landed(" in s for s in removed)
    assert "nvmtl_vk_protected_mark" not in ADDED and "waitUntilCompleted" not in ADDED


KERNEL = r"""
#include <atomic>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>
#include <vector>
#include <cstdint>
#include <cstdio>
using namespace std::chrono;
using namespace std::chrono_literals;
using task_t = int;
using IOReturn = int;
enum { kIOReturnSuccess, kIOReturnBusy, kIOReturnNoResources, kIOReturnBadArgument,
       kIOReturnNotFound, kIOReturnUnsupported, kIOReturnNotPermitted };
struct IOExternalMethodArguments {
    unsigned scalarInputCount, scalarOutputCount;
    const uint64_t *scalarInput;
    uint64_t *scalarOutput;
};
static task_t current_task() { return 7; }
using IOLock = std::mutex;
static IOLock table;
static std::condition_variable events;
static std::atomic<int> sleeping, timeouts;
static IOLock *IOLockAlloc() { return &table; }
static void IOLockFree(IOLock *) { assert(false); }
static void IOLockLock(IOLock *l) { l->lock(); }
static void IOLockUnlock(IOLock *l) { l->unlock(); }
static void IOLockWakeup(IOLock *, void *, bool one) { assert(!one); events.notify_all(); }
enum { THREAD_UNINT, THREAD_AWAKENED, kMillisecondScale };
static void clock_interval_to_deadline(int ms,int,uint64_t *d) {
    assert(ms==500);
    *d=duration_cast<nanoseconds>((steady_clock::now()+milliseconds(ms)).time_since_epoch()).count();
}
static int IOLockSleepDeadline(IOLock *l,void *,uint64_t d,int) {
    std::unique_lock<std::mutex> lock(*l,std::adopt_lock);
    ++sleeping;
    auto rc=events.wait_until(lock,steady_clock::time_point(nanoseconds(d)));
    --sleeping;
    lock.release();
    if(rc==std::cv_status::timeout){ ++timeouts; return -1; }
    return THREAD_AWAKENED;
}
struct OSObject {
    std::atomic<int> refs{1};
    void release() { assert(refs.fetch_sub(1)>1); }
    OSObject *take() { ++refs; return this; }
};
struct IORegistryEntry:OSObject { bool init(){return true;} };
static IORegistryEntry key;
#define OSTypeAlloc(T) (&::key)
static bool OSCompareAndSwapPtr(void *x,void *y,void *volatile *p) {
    if (*p!=x) return false;
    *p=y; return true;
}
struct Client { OSObject obj; char pad[0x40-sizeof(OSObject)]; char *surface; };
using Callback=void(*)(void*,void*,unsigned,unsigned long long,unsigned long long);
struct Surface {
    char pad[0x10]; unsigned sid=77; char pad2[0x38-0x14];
    void *current=nullptr;
    char pad3[0x210-0x40]; unsigned syncing=0; char pad4[0x228-0x214];
    unsigned ro=0,rw=0;
    OSObject cache;
    Callback control=nullptr;
    void *key=nullptr;
    std::mutex mutex;
    std::condition_variable wake;
    std::atomic<int> second{0}, pixel{0};
    // +0x38 may be cleared on last cache release. Keep one observer ref
    // throughout these tests so a late pageOff also exercises an empty table.
    int lock(bool avoid=false) {
        std::unique_lock<std::mutex> l(mutex);
        if (avoid && current) return int(0xe00002ccu);
        if (syncing) {
            ++second;
            wake.wait(l,[&]{return !syncing;});
            --second;
        }
        if (current) {
            assert(current==&cache);
            cache.take(); current=nullptr; ++syncing;
            l.unlock();
            control(key,&cache,0,0,0);
            l.lock();
            --syncing; cache.release(); wake.notify_all();
        }
        ++ro; int result=pixel; --ro; return result;
    }
} s, other;
static_assert(offsetof(Surface,current)==0x38 && offsetof(Surface,syncing)==0x210);
static_assert(offsetof(Surface,ro)==0x228 && offsetof(Surface,rw)==0x22c);
static_assert(offsetof(Client,surface)==0x40);
static Client sc;
static OSObject uc;
static void *nvXeSurfRoot(){return &uc;}
extern "C" OSObject *_ZN13IOSurfaceRoot17userClientForTaskEP4task(void *,task_t t) {
    return t==7?uc.take():nullptr;
}
extern "C" OSObject *_ZNK23IOSurfaceRootUserClient19retainSurfaceClientEj(void *u,unsigned id) {
    return u==&uc && id==77?sc.obj.take():nullptr;
}
static OSObject *_ZN9IOSurface25deviceCacheForAcceleratorEPvjj(void *p,void *k,unsigned id,unsigned) {
    assert(id!=0);
    auto &s=*(Surface*)p;
    s.key=k; return s.cache.take();
}
static Surface &surface(void *cache){return cache==&s.cache?s:other;}
static void _ZN20IOSurfaceDeviceCache14setControlFuncEPvPFvS0_PS_jyyE(void *c,void *,Callback fn) {
    surface(c).control=fn;
}
static void _ZN20IOSurfaceDeviceCache10setCurrentEv(void *c) {
    auto &s=surface(c);
    std::lock_guard<std::mutex> l(s.mutex);
    if (!s.current || s.current==c) s.current=c;
}
""" + next(s for s in ADDED.splitlines() if s.startswith("struct NVXeAppOwner")) + "\n" + CORE + r"""
static NVXeAppOwner a{true,false},b{true,false};
static int call(NVXeAppOwner &o, uint64_t op, uint64_t v,uint64_t &out, task_t task=7) {
    uint64_t args[]={op,v};
    IOExternalMethodArguments m{2,1,args,&out};
    return nvXeAppSyncSelector(&o,task,&m);
}
static uint64_t begin(NVXeAppOwner &o) {
    uint64_t n=0; assert(!call(o,1,77,n) && n); return n;
}
static void finish(NVXeAppOwner &o,uint64_t n) {
    uint64_t out; assert(!call(o,2,n,out));
}
template<class F> static void until(F f) {
    auto end=steady_clock::now()+350ms;
    while (!f()) { assert(steady_clock::now()<end); std::this_thread::yield(); }
}
static std::thread first, second;
static std::atomic<int> observed, observed2;
extern "C" void startReader() {
    assert(s.lock(true)==int(0xe00002ccu)); // 0x918b
    observed=observed2=-1;
    first=std::thread([]{observed=s.lock();});
    until([]{return sleeping==1;});
    second=std::thread([]{observed2=s.lock(true);}); // +0x38 is clear, still sleeps at 0x9338
    until([]{return s.second==1;});
    assert(observed==-1 && observed2==-1);
}
extern "C" void checkPixels(int want,int early) {
    if (early) { first.join(); second.join(); assert(observed==want && observed2==want); }
    else assert(s.lock()==want);
    assert(!timeouts && s.cache.refs==1);
}
extern "C" void cpuHold(int held){s.ro=held;}
extern "C" int rawPixel(){return s.pixel.load();}
extern "C" int avoidRead(){return s.lock(true);}
extern "C" void writePixels(int n){s.pixel=n;}
extern "C" int invoke(const uint64_t *in,uint64_t *out) {return call(a,in[0],in[1],*out);}
extern "C" void clean() {
    for(auto &w:gXeAppSync)assert(!w.owner && !w.cache);
    assert(uc.refs==1 && sc.obj.refs==1 && s.cache.refs==1 && other.cache.refs==1);
}
extern "C" void kernelTests() {
    assert(nvXeAppInit());
    sc.surface=(char*)&s;
    uint64_t out=0;
    assert(call(a,1,77,out,8)==kIOReturnNotPermitted);
    assert(call(a,1,76,out)==kIOReturnNotPermitted);
    s.current=&uc; assert(call(a,1,77,out)==kIOReturnBusy && s.current==&uc);
    s.current=nullptr; s.ro=1; assert(call(a,1,77,out)==kIOReturnBusy);
    s.ro=0; s.rw=1; assert(call(a,1,77,out)==kIOReturnBusy); s.rw=0;
    auto x=begin(a), y=begin(b);
    assert(call(b,3,x,out)==kIOReturnNotFound);
    s.control(&key,&s.cache,2,0,0); s.control(&uc,&s.cache,0,0,0);
    std::atomic<bool> passed=false;
    std::thread reader([&]{s.lock(); passed=true;});
    until([]{return sleeping==1;});
    finish(b,y);
    auto z=begin(b);
    assert(!passed && z>y);
    finish(a,x);
    until([&]{return passed.load();}); reader.join(); // z still live
    assert(call(a,2,x,out)==kIOReturnNotFound);
    sc.surface=(char*)&other; // reused numeric ID, different cache
    auto replacement=begin(a);
    finish(a,replacement); other.lock(); assert(s.cache.refs==2);
    sc.surface=(char*)&s;
    finish(b,z); s.lock(); clean();
    for(unsigned i=0;i<sizeof gXeAppSync/sizeof *gXeAppSync;++i) begin(b);
    assert(call(a,1,77,out)==kIOReturnNoResources);
    std::vector<std::thread> waiters;
    for(int i=0;i<6;++i) waiters.emplace_back([]{nvXeAppSyncControl(&key,&s.cache,0,0,0);});
    until([]{return sleeping==6;});
    assert(!nvXeAppRetire(&b,0)); // clientClose
    for(auto &t:waiters)t.join();
    assert(!nvXeAppRetire(&b,0) && call(b,1,77,out)!=0); // free and late begin
    assert(!timeouts); s.lock(); clean();
    auto stuck=begin(a);
    s.lock(); assert(timeouts==1); timeouts=0;
    finish(a,stuck); clean();
}
"""

IO = r"""
#include <assert.h>
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
typedef int kern_return_t;
#include <IOKit/IOReturn.h>
#define IOConnectCallScalarMethod testCall
static int g_mark_conn=1;
static int nvmtl_mark_conn(void) { return 1; }
static _Atomic int calls, logs, done, cancel, failCancel;
#define nvlog(...) (++logs)
static int IOConnectCallScalarMethod(int c,unsigned sel,const uint64_t *in,unsigned n,
                                    uint64_t *out,uint32_t *count) {
    assert(sel==22 && c==1 && n==2 && *count==1);
    ++calls;
    if(in[0]==2)++done;
    if(in[0]==3){++cancel; if(failCancel) return kIOReturnBusy;}
    return invoke(in,out);
}
""" + VK

LEGACY = r"""
#include <stdint.h>
static int error;
static int invoke(const uint64_t *in,uint64_t *out){return error;}
""" + IO + r"""
int main(int argc,char **argv) {
    error=atoi(argv[1]) ? kIOReturnBadArgument : kIOReturnUnsupported;
    dispatch_apply(128,dispatch_get_global_queue(0,0),^(size_t i){assert(!app_surf_begin(77));});
    assert(calls==1 && logs==1 && !done && !cancel);
}
"""

PLUGIN = r"""
#import <Foundation/Foundation.h>
extern void cpuHold(int);
extern int rawPixel(void), avoidRead(void);
extern int invoke(const uint64_t *,uint64_t *);
extern void startReader(void), checkPixels(int,int), writePixels(int), clean(void), kernelTests(void);
""" + IO + r"""
@interface XeMTLTexture : NSObject {
@public
    XeMTLTexture *_parent;
    unsigned _surf,_plane;
    BOOL _hostImg,_po,_isDrawable,protected,valid;
    int _hostState,_hostBuf;
    struct {unsigned w,bw,bh,layers,bpp;} _i;
}
- (BOOL)nvmtlSurfaceCopyable;
@end
static int pixel, locks;
@implementation XeMTLTexture
- (BOOL)nvmtlSurfaceOut {
    ++locks;
    if (avoidRead()==(int)0xe00002ccu) return NO;
    writePixels(pixel);
    return YES;
}
- (BOOL)nvmtlSurfaceCopyable {return valid;}
@end
@interface XeMTLSubmissionPart : NSObject {
@public
    NSSet *surfaces;
    id waitEvent;
    NSSet<NSNumber *> *appLegacy;
    NSMutableDictionary<NSNumber *,NSNumber *> *appTokens;
}
@end
@implementation XeMTLSubmissionPart @end
@interface XeMTLCommandBuffer : NSObject {
@public
    NSArray *_parts;
    BOOL _scheduleAfterPublish,_protAssociated;
}
@end
@implementation XeMTLCommandBuffer @end
static const char *process="App";
#define getprogname() process
#define IOSurfaceGetID(s) (s)
#define IOSurfaceGetBytesPerRowOfPlane(s,p) 256
#define nvmtl_surface_sync(r) (r)
#define nvmtl_prot_is_protected(r) ((r)->protected)
static int refuse, xferError, xfers;
static int nvmtl_host_off_sentinel(void) {return 0;}
static int nvmtl_vk_surface_host_on(void) {return 1;}
static int nvmtl_vk_surface_host_get(unsigned s,int *buf){*buf=1;return refuse;}
static int nvmtl_surface_host_xfer(XeMTLTexture *r,size_t row,int toImage) {
    assert(!toImage && row==256 && r->_hostState==1 && r->_hostBuf);
    ++xfers;
    if(!xferError) writePixels(pixel);
    return xferError;
}
""" + APP + r"""
int main(void) {
  @autoreleasepool {
    kernelTests();
    XeMTLTexture *r=[XeMTLTexture new]; r->_surf=77; r->valid=YES; r->_i.w=64; r->_i.bpp=4;
    XeMTLSubmissionPart *part=[XeMTLSubmissionPart new]; part->surfaces=[NSSet setWithObject:r];
    XeMTLCommandBuffer *cb=[XeMTLCommandBuffer new]; cb->_parts=@[part];
    process="WindowServer"; nvmtl_app_mark_pending(cb); process="App";
    cb->_protAssociated=YES; nvmtl_app_mark_pending(cb); cb->_protAssociated=NO;
    r->protected=YES; nvmtl_app_mark_pending(cb); r->protected=NO;
    assert(!calls && !part->appTokens);
    r->valid=NO; nvmtl_app_mark_pending(cb);
    assert(cb->_scheduleAfterPublish && !part->appTokens && !r->_hostState);
    nvmtl_app_abort(cb);
    cb->_scheduleAfterPublish=NO; r->valid=YES; part->waitEvent=@1;
    refuse=1; nvmtl_app_mark_pending(cb);
    assert(r->_hostState==-1 && !part->appTokens && !cb->_scheduleAfterPublish);
    nvmtl_app_abort(cb);
    refuse=0; r->_hostState=0; part->waitEvent=nil;
    for(int i=0;i<256;++i) @autoreleasepool {
        r->_hostImg=(i>>1)&1;
        nvmtl_app_mark_pending(cb);
        assert(part->appTokens.count==1 && !cb->_scheduleAfterPublish);
        int early=i&1;
        if(early) startReader();
        pixel=i+1;
        if(r->_hostImg) writePixels(pixel); // GPU writes physical pages before fence
        assert(!nvmtl_app_publish(part) && !part->appTokens);
        checkPixels(pixel,early);
        clean();
    }
    assert(done==256 && !cancel && xfers==128);
    r->_hostImg=NO;
    for(int failure=-1;failure>=-2;--failure) for(int transfer=0;transfer<=1;++transfer) {
        nvmtl_app_mark_pending(cb);
        startReader();
        int result=transfer?0:failure;
        xferError=failure;
""" + ADDED[ADDED.index("        const BOOL appWrite"):ADDED.index("        if (!appWrite) for")] + r"""
        assert(result==failure);
        nvmtl_app_abort(cb);
        checkPixels(256,1);
        clean();
    }
    assert(done==256 && cancel==4);
    XeMTLSubmissionPart *next=[XeMTLSubmissionPart new]; next->surfaces=part->surfaces;
    cb->_parts=@[part,next]; xferError=0;
    nvmtl_app_mark_pending(cb);
    assert(part->appTokens.count && next->appTokens.count);
    startReader();
    pixel=257; assert(!nvmtl_app_publish(part)); pixel=258; assert(!nvmtl_app_publish(next));
    checkPixels(258,1);
    XeMTLTexture *stranger=[XeMTLTexture new];
    stranger->_hostImg=YES; stranger->_surf=76;
    next->surfaces=[NSSet setWithObject:stranger];
    nvmtl_app_mark_pending(cb);
    assert(!part->appTokens && !next->appTokens && cb->_scheduleAfterPublish && cancel==5);
    nvmtl_app_abort(cb);
    clean();
    cb->_parts=@[part];
    XeMTLCommandBuffer *b=[XeMTLCommandBuffer new]; b->_parts=@[next];
    XeMTLTexture *alias=[XeMTLTexture new];
    alias->_surf=77; alias->_hostImg=YES;
    next->surfaces=[NSSet setWithObject:alias];
    dispatch_queue_t q=dispatch_queue_create("ordered",DISPATCH_QUEUE_SERIAL);
    // A waits with CPU lock held at begin. B uses another root for the same ID.
    for(int mode=0;mode<3;++mode) {
        r->_hostImg=mode==1;
        r->_hostState=mode==2 ? -1 : 1;
        part->waitEvent=@1; cb->_scheduleAfterPublish=NO;
        cpuHold(1);
        nvmtl_app_mark_pending(cb);
        assert(!part->appTokens && part->appLegacy && !cb->_scheduleAfterPublish);
        dispatch_semaphore_t event=dispatch_semaphore_create(0);
        int want=300+mode*2;
        __block int resultA=-1, resultB=-1;
        dispatch_async(q,^{
            assert(!dispatch_semaphore_wait(event,dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC)));
            pixel=want;
            if(r->_hostImg) writePixels(pixel);
            resultA=nvmtl_app_publish(part);
        });
        cpuHold(0);
        nvmtl_app_mark_pending(b);
        if(mode==2) assert(!next->appTokens && next->appLegacy);
        else assert(next->appTokens.count==1 && avoidRead()==(int)0xe00002ccu);
        dispatch_semaphore_signal(event);
        dispatch_sync(q,^{
            assert(!resultA && locks==(mode==2));
            // Inspect physical pages without consuming B's current cache.
            assert(rawPixel()==want);
            writePixels(want+1);
            resultB=nvmtl_app_publish(next);
        });
        assert(!resultB && !part->appLegacy && !next->appLegacy);
        checkPixels(want+1,0); clean();
    }
    assert(!nvmtl_app_legacy.count);
    // Retry on each operation, including saturation with no successful cancels.
    for(int op=1;op<=3;++op) {
        uint64_t x=app_surf_begin(77), y=app_surf_begin(77);
        assert(x && y);
        failCancel=1; app_surf_cancel(x); failCancel=0;
        assert(nvmtl_app_pending==1);
        if(op==1) {
            uint64_t z=app_surf_begin(77);
            assert(z && !nvmtl_app_pending && app_surf_done(z));
        }
        if(op==3) app_surf_cancel(y); else assert(app_surf_done(y));
        assert(!nvmtl_app_used && !nvmtl_app_pending); clean();
    }
    uint64_t tokens[256];
    for(int i=0;i<256;++i) assert((tokens[i]=app_surf_begin(77)));
    failCancel=1;
    for(int i=0;i<256;++i) app_surf_cancel(tokens[i]);
    assert(!app_surf_begin(77) && nvmtl_app_pending==256);
    failCancel=0;
    nvmtl_app_mark_pending(b);
    assert(next->appTokens.count && !nvmtl_app_pending && nvmtl_app_used==1);
    nvmtl_app_abort(b);
    assert(!nvmtl_app_used);
    clean();
  }
}
"""


def main():
    contracts()
    with tempfile.TemporaryDirectory() as folder:
        def run(*args):
            subprocess.run(args, cwd=folder, check=True, timeout=30)
        flags = ["-O1", "-g0", "-fno-omit-frame-pointer", "-fsanitize=address,undefined",
                 "-fno-sanitize-recover=all", "-fblocks"]
        for name, source in (("kernel.cpp", KERNEL), ("app.m", PLUGIN), ("legacy.c", LEGACY)):
            (Path(folder) / name).write_text(source)
        run("clang", *flags, "-std=gnu11", "legacy.c", "-o", "legacy")
        for error in ("1", "0"):
            run("./legacy", error)
        run("clang++", *flags, "-std=c++17", "-c", "kernel.cpp")
        run("clang", *flags, "-std=gnu11", "-fobjc-arc", "-c", "app.m")
        run("clang++", *flags, "app.o", "kernel.o", "-framework", "Foundation", "-o", "publish")
        run("./publish")
    print("PASS: 25G342 app sync, 256 pixel interleavings, 3 ordered A/B cases, deferred cancel saturation, ownership, close, cancel, deadline and legacy ABI (ASan/UBSan)")


if __name__ == "__main__":
    main()
