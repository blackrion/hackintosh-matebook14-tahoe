#!/usr/bin/env python3
"""Replay pinned B1 code with an IODisplay leaf, queued thread call and fake panel."""
import json
import os
from pathlib import Path
import sys
import tempfile

from _native import SANITIZE, WARN, run_native

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform/tools"))


def main():
    pins = os.getenv("FLMH_CANARY_PINS")
    if not pins:
        print("SKIP brightness (set FLMH_CANARY_PINS for offline replay)")
        return
    import upstream_canary as uc
    targets = uc.load_targets(json.loads(uc.MANIFEST.read_text()))
    target, = [t for t in targets if t["upstream"] == "wtl_nvidia_gfx_core"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        result = uc.run_target(target, root, ROOT, pins=Path(pins))
        if result["error"] or any(p["status"] != "ok" for p in result["patches"]):
            raise RuntimeError(result)
        core, = root.glob(".canary-" + target["name"] + "-????????")
        cpp = (core / "kexts/XeGfxDisplay/src/XeGfxDisplay.cpp").read_text()
        hook = (core / "gpu/xkpi/src/i915/xg_display_hook.c").read_text()
        handler = cpp[cpp.index("static const SInt32 kXeGfxMinBacklight"):
                      cpp.index("void\nXeGfxFramebuffer::systemWillShutdown")]
        kms = hook[hook.index("/* B1: the panel's backlight"):hook.index("/*\n * E3: the adapter's vblank")]
        print(run_native("brightness", ENV + kms + handler + CASES, "cpp",
                         ["-std=c++17", *WARN, *SANITIZE, "-Wno-unused-parameter"]))


ENV = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <algorithm>
using SInt32 = int32_t;
using UInt32 = uint32_t;
using u32 = uint32_t;
using u64 = uint64_t;
using XeGfxKmsBacklightFn = u32(*)(void*,int,u32*);
#define XLOG(...) ((void)0)
#define OSDeclareDefaultStructors(...)
#define OSDefineMetaClassAndStructors(...)
#define APPLE_KEXT_OVERRIDE
#define OSDynamicCast(T, obj) dynamic_cast<T*>(obj)
#define OSTypeAlloc(T) new T
#define OSSafeReleaseNULL(p) do { if (p) (p)->release(); (p)=nullptr; } while (0)
#define kIODisplayParametersCommitKey "commit"
enum { kIOMessageServicePropertyChange=0xe0000130u, XEGFX_OK=0, XG_KMS_OK=0,
       XG_KMS_ERR_NOT_READY=1, XG_KMS_ERR_UNSUPPORTED=2 };
static u64 tick;
static u64 mach_absolute_time(){ return tick; }
static void nanoseconds_to_absolutetime(u64 ns,u64 *v){ *v=ns; }
static void IOSleep(int){ assert(false); }
using IOLock=bool;
static IOLock locked;
static IOLock *IOLockAlloc(){ return &locked; }
static void IOLockFree(IOLock *p){ assert(!*p); }
static void IOLockLock(IOLock *p){ assert(!*p); *p=true; }
static void IOLockUnlock(IOLock *p){ assert(*p); *p=false; }
using thread_call_param_t=void*;
using thread_call_t=void(*)(void*,void*);
static thread_call_t fire;
static void *owner;
static bool queued;
static thread_call_t thread_call_allocate(thread_call_t f,void *p){ owner=p; return fire=f; }
static void thread_call_enter(thread_call_t){ queued=true; }
static void thread_call_cancel(thread_call_t){ queued=false; }
static bool thread_call_free(thread_call_t){ return true; }
static void drain(){ while(queued){ queued=false; fire(owner,nullptr); } }
struct OSSymbol {
    const char *name;
    const char *getCStringNoCopy()const{ return name; }
    bool isEqualTo(const char *s)const{ return !strcmp(name,s); }
};
static OSSymbol keys[]={{"brightness"},{"linear-brightness"},{"usable-linear-brightness"},
                        {"brightness-probe"},{"linear-brightness-probe"},{"commit"},{"other"}};
static const OSSymbol *gIODisplayBrightnessKey=keys, *gIODisplayLinearBrightnessKey=keys+1,
    *gIODisplayUsableLinearBrightnessKey=keys+2,*gIODisplayBrightnessProbeKey=keys+3,
    *gIODisplayLinearBrightnessProbeKey=keys+4,*gIODisplayParametersKey=keys+6;
struct OSData;
struct OSObject { virtual ~OSObject()=default; void release(){} };
struct OSDictionary:OSObject {
    int value[5]={};
    bool leaf=false;
    bool getObject(const char* k){ return leaf && !strcmp(k,"value"); }
    static OSDictionary *withCapacity(int){ static OSDictionary d; return &d; }
    static OSDictionary *withDictionary(OSDictionary *d){ return d; }
};
static int notices;
struct IODisplay {
    OSDictionary *root=nullptr;
    OSObject *copyProperty(const OSSymbol*){ return root; }
    bool setProperty(const OSSymbol*,OSDictionary *p){ root=p; return true; }
    static void addParameter(OSDictionary*,const OSSymbol*,int,int){}
    static bool setParameter(OSDictionary *d,const OSSymbol *s,int n){
        assert(!locked && n>=0 && n<=100); d->value[s-keys]=n; return true;
    }
    void messageClients(u32 type,void *p,size_t n){
        assert(!locked && type==kIOMessageServicePropertyChange);
        auto name=keys[notices++%3].name;
        assert(n==std::max(size_t(16),strlen(name)+1) && !strcmp(name,(char*)p));
        for(size_t i=strlen(name);i<n;++i) assert(!((char*)p)[i]);
        assert(root->value[2]>=5);
    }
};
static constexpr int gIOServicePlane=1;
static void (*afterRetain)();
static int destroyed, handlersFreed, finalPref;
struct IORegistryEntry {
    int refs=1;
    virtual ~IORegistryEntry()=default;
    void retain(){ assert(refs>0); ++refs; }
    void release(){ assert(!locked && refs>0); if(!--refs) delete this; }
};
struct XeGfxFramebuffer:IORegistryEntry {
    int pref=-1;
    ~XeGfxFramebuffer() override { assert(!locked); finalPref=pref; ++destroyed; }
    void rememberUserBacklight(int n){ assert(refs>=2 && n>=5 && n<=100); pref=n; }
};
struct IODisplayParameterHandler {
    IORegistryEntry *parent=nullptr;
    int refs=1;
    void retain(){++refs;}
    bool init(){return true;}
    virtual ~IODisplayParameterHandler()=default;
    virtual void free(){}
    void release(){ if(!--refs){ free(); delete this; ++handlersFreed; } }
    void detach(IORegistryEntry *p){ assert(parent==p); parent=nullptr; }
    IORegistryEntry *copyParentEntry(int plane){
        assert(!locked && plane==gIOServicePlane);
        auto *p=parent;
        if(p) p->retain();
        if(afterRetain) afterRetain();
        return p;
    }
};
struct intel_panel { struct { u32 min=0,max=456,level=251; bool present=true,enabled=true; } backlight; };
struct drm_device { struct { bool connection_mutex=false; } mode_config; };
static drm_device dev;
static struct State { bool crtc=true; } state;
static struct intel_connector {
    intel_panel panel;
    struct { drm_device *dev; State *state; } base;
} connector;
static intel_connector *gXgKmsEdp=&connector;
static bool gXgKmsModesReady=true, ignoreWrite;
static int writes, last;
static void (*duringWrite)();
#define READ_ONCE(x) (x)
#define pr_info(...) ((void)0)
static u64 ktime_get_ns(){return tick;}
static void xg_dyn_psr_kick_src(int src){ assert(src==3); }
static void drm_modeset_lock(bool *l,void*){assert(!*l && !locked); *l=true;}
static void drm_modeset_unlock(bool *l){assert(*l); *l=false;}
static void intel_backlight_set_acpi(State *s,u32 pct,u32 max){
    assert(s->crtc && dev.mode_config.connection_mutex && !locked && pct<=max && max==100);
    ++writes; last=pct;
    if (duringWrite) duringWrite();
    if (!ignoreWrite) connector.panel.backlight.level=(456*pct+50)/100;
}
"""

CASES = r"""
static IODisplay display;
static XeGfxBacklightHandler *bl;
static bool set(int k,u32 n){
    OSDictionary leaf; leaf.leaf=true;
    // Tahoe setForKey writes the original, range-checked leaf only on success.
    if(!bl->doIntegerSet(&leaf,keys+k,std::min(n,100u)))return false;
    if(k<5) display.root->value[k]=std::min(n,100u);
    return true;
}
static void passB(XeGfxFramebuffer *fb){
    auto v=display.root->value;
    assert(set(0,75)); drain();
    assert(v[0]==75 && v[1]==55 && last==55 && fb->pref==55);
    xgBacklightModeChanged(bl); // 120 Hz HiDPI desktop reduced for the 10 s hold
    tick+=10824000000ULL;
    xgBacklightModeChanged(bl); // restored at 15:46:30.822
    const u64 restored=tick;
    auto at=[&](u64 ms){ tick=restored+ms*1000000; };
    // CoreDisplay repeats the old linear value during setmode's 2 s wait.
    at(1014); assert(set(1,55)); drain();
    at(2013); assert(set(1,55)); drain();
    // Gamma and EDR finish at +2169/+2252 ms without changing the mode.
    at(2300); assert(set(0,45)); drain();
    const int prior=writes, sent=notices;
    at(2822); const bool accepted=set(1,55); drain();
    at(3300); // WTL reads one second after setting perceptual brightness.
    assert(v[0]==45 && v[1]==21 && v[2]==21 && last==21 && fb->pref==21);
    assert(!accepted && !queued && writes==prior && notices==sent);
    assert(set(0,75)); drain();
    at(3831); assert(set(1,55)); drain();
    at(4300);
    assert(v[0]==75 && v[1]==55 && v[2]==55 && last==55 && fb->pref==55);
}
static void replayBoundaries(){
    xgBacklightModeChanged(bl);
    const u64 start=tick;
    assert(set(0,45)); drain();
    tick=start+2822000000ULL;
    assert(!set(1,55) && !queued);
    tick=start+3999999999ULL;
    assert(!set(1,55) && !queued && last==21);
    tick=start+4000000000ULL;
    assert(set(1,55)); drain(); assert(last==55);

    // A new linear choice ends protection, even if followed by a return
    // to the exact old value before expiry.
    xgBacklightModeChanged(bl);
    assert(set(0,45) && set(1,46) && set(1,55)); drain(); assert(last==55);
    // A request below the floor is distinct from a replay of 5%.
    assert(set(1,5)); drain();
    xgBacklightModeChanged(bl);
    assert(set(0,45) && set(1,0)); drain(); assert(last==5);
}
static void teardown(){
    afterRetain=duringWrite=nullptr;
    auto *p=bl->parent;
    assert(bl->refs==2 && p->refs==2);
    bl->disconnect();
    bl->detach(p);
    bl->release();
    bl=nullptr;
    p->release();
    assert(p->refs==1); // only the active callback still owns the framebuffer
}
static void raceTeardown(bool beforeCast){
    int prior=writes, frames=destroyed, handlers=handlersFreed;
    bl=XeGfxBacklightHandler::with(xg_kms_backlight,nullptr,55,true);
    bl->parent=new XeGfxFramebuffer;
    assert(bl->setDisplay(&display) && set(0,45));
    if(beforeCast) afterRetain=teardown;
    else duringWrite=teardown;
    drain();
    assert(!bl && !queued && !locked && writes==prior+!beforeCast);
    assert(destroyed==frames+1 && finalPref==-1 && handlersFreed==handlers+1);
}
int main(){
    (void)kXeGfxUserBacklight;
    connector.base={&dev,&state};
    u32 level=0;
    assert(!xg_kms_backlight(nullptr,-1,&level) && level==55 && !writes);
    bl=XeGfxBacklightHandler::with(xg_kms_backlight,nullptr,level,true);
    assert(bl);
    auto *fb=new XeGfxFramebuffer;
    bl->parent=fb;
    assert(bl->setDisplay(&display));
    auto v=display.root->value;
    assert(v[0]==75 && v[1]==55 && v[2]==55);
    xgBacklightModeChanged(bl);
    assert(set(0,45) && v[0]==45 && v[1]==21 && v[2]==21 && notices==3 && !writes);
    drain(); assert(last==21 && fb->pref==21);
    assert(set(4,55) && v[3]==75 && set(3,45) && v[4]==21 && !queued && notices==3);
    tick+=500000000;
    assert(!set(1,55) && v[0]==45 && v[1]==21 && !queued);
    assert(set(0,75) && set(5,0) && !set(6,1)); drain();
    assert(v[0]==75 && v[1]==55 && last==55 && fb->pref==55);
    assert(!xg_kms_backlight(nullptr,-1,&level) && level==55);
    xgBacklightModeChanged(bl);
    assert(set(0,45) && set(1,46) && v[0]==68);
    drain(); assert(last==46 && writes==3);
    xgBacklightModeChanged(bl); assert(set(0,70));
    tick+=5000000000ULL; assert(set(1,46)); drain(); assert(last==46);
    passB(fb);
    replayBoundaries();
    assert(set(0,0)); drain(); assert(last==5 && v[2]==5);
    assert(set(1,0)); drain(); assert(last==5 && v[2]==5);
    assert(set(0,999)); drain(); assert(last==100);
    for(int i=1;i<=100;i++){
        assert(set(0,i)); int prev=last; drain();
        assert(last>=5 && last<=100 && (i==1 || last>=prev) && v[0]==i && v[1]==last);
    }
    xgBacklightSetBlank(bl,true); drain(); assert(last==0);
    assert(set(0,45) && !queued); xgBacklightSetBlank(bl,false); drain();
    assert(last==21 && fb->pref==21);
    assert(bl->doIntegerSet(nullptr,keys,0)); drain(); assert(last==5 && fb->pref==21);
    xgBacklightSetBlank(bl,false); drain(); assert(last==21);
    duringWrite=[](){ duringWrite=nullptr; assert(set(0,75)); drain(); };
    assert(set(0,50)); drain(); assert(last==55 && fb->pref==55);
    int count=writes;
    state.crtc=false;
    assert(set(0,45)); drain(); assert(writes==count && fb->pref==55);
    assert(bl->doUpdate() && v[0]==75 && v[1]==55 && v[2]==55);
    state.crtc=true;
    ignoreWrite=true; assert(set(0,45)); drain();
    assert(fb->pref==55 && bl->setDisplay(&display) && v[0]==75);
    ignoreWrite=false;
    auto &b=connector.panel.backlight;
    b.enabled=false; assert(xg_kms_backlight(nullptr,20,&level)==XG_KMS_ERR_NOT_READY);
    b.enabled=true; b.max=0; assert(xg_kms_backlight(nullptr,20,&level)==XG_KMS_ERR_NOT_READY);
    b.max=456; b.present=false; assert(xg_kms_backlight(nullptr,20,&level)==XG_KMS_ERR_UNSUPPORTED);
    b.present=true; gXgKmsModesReady=false; assert(xg_kms_backlight(nullptr,20,&level)==XG_KMS_ERR_NOT_READY);
    assert(!dev.mode_config.connection_mutex && writes==count+1);
    gXgKmsModesReady=true;
    assert(set(0,70) && set(0,60) && bl->refs==2);
    bl->disconnect(); drain();
    assert(writes==count+1 && bl->refs==1 && !set(0,50));
    assert(!bl->setDisplay(nullptr) && !set(0,30));
    bl->detach(fb);
    bl->release();
    assert(fb->refs==1);
    fb->release();
    raceTeardown(true);
    raceTeardown(false);
    puts("PASS brightness: native leaves/messages, Pass B, replay boundaries, slider, PM, KAPI, failures and in-flight teardown");
}
"""

if __name__ == "__main__":
    main()
