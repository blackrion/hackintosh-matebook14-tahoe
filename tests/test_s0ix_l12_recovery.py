#!/usr/bin/env python3
"""Offline ASan+UBSan regression test for S0ixStandby PCI-PM L1.2 recovery state machine.

Extracts the real patched L1.2 C++ code directly from subsystems/power-s0ix/patch/s0ix-mtl-flmh.patch
and executes 9 boundary suites under clang++ -std=c++17 -fsanitize=address,undefined -Wall -Werror.
"""
from __future__ import annotations

import unittest

from _native import run_native
from _paths import REPO

PATCH = REPO / "subsystems/power-s0ix/patch/s0ix-mtl-flmh.patch"


def _post_file(filename: str) -> str:
    """Return all post-image lines (' ' and '+') for one file inside s0ix-mtl-flmh.patch."""
    lines = PATCH.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    active = False
    for line in lines:
        if line.startswith("diff --git "):
            active = line.endswith(f" b/{filename}")
            continue
        if not active or line.startswith(("+++ ", "--- ", "@@ ", "index ")):
            continue
        if line.startswith(("+", " ")):
            out.append(line[1:])
    return "\n".join(out)


def _span(text: str, start: str, end: str | None = None) -> str:
    i = text.index(start)
    return text[i:] if end is None else text[i:text.index(end, i)]


class S0ixL12RecoveryTests(unittest.TestCase):
    def test_l12_recovery_state_machine(self) -> None:
        pci = _post_file("S0ixStandby/S0ixPci.cpp")
        pm = _post_file("S0ixStandby/S0ixStandby.cpp")
        hpp = _post_file("S0ixStandby/S0ixStandby.hpp")

        members = _span(hpp, "\t// FLMH RP10/SN740 only.", "\tvoid setupPciDump();")
        pci_body = _span(pci, "static uint32_t l12TPowerOnUs(")
        pm_cb = _span(pm, "IOReturn S0ixStandby::powerStateWillChangeTo(", "void S0ixStandby::onSleep()")
        sleep_blk = _span(pm, "\tif (l12Lock) {\n\t\tIOLockLock(l12Lock);\n\t\tl12Window", "\tif (pciDump) pciSleep();")
        wake_blk = _span(pm, "\tif (l12Lock) {\n\t\tIOLockLock(l12Lock);\n\t\tif (ep12 && !l12Stopping) {\n\t\t\tl12Capture(l12Trace.wake);", "\t// Leave the EC GPE enable set:")
        timer_fn = _span(pm, "void S0ixStandby::l12TimerFired(", "void S0ixStandby::publishTimerFired(")

        src = f"""
#include <cassert>
#include <cstdlib>
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>
#include <algorithm>

using UInt8 = uint8_t;
using IOPMPowerFlags = unsigned;
using IOReturn = int;
constexpr int kIOReturnSuccess=0, kIOPMAckImplied=0, kIOPMSleepCapability=1, kSleepTypeDeepIdle=2;
constexpr int kIOPCIDeviceOffState=0, kIOPCIDeviceDozeState=1, kIOPCIDeviceOnState=2;
struct OSObject {{ virtual ~OSObject() = default; }};
struct OSNumber : OSObject {{ unsigned unsigned32BitValue() {{ return kSleepTypeDeepIdle; }} }};
#define OSDynamicCast(T,p) dynamic_cast<T*>(p)
#define OSSafeReleaseNULL(p) ((p)=nullptr)
static std::string logLine;
#define LOG(...) do {{ char msg[160]; snprintf(msg,sizeof(msg),__VA_ARGS__); logLine=msg; }} while(0)
struct IOLock {{ bool held=false; }};
static void IOLockLock(IOLock *p) {{ assert(p && !p->held); p->held=true; }}
static void IOLockUnlock(IOLock *p) {{ assert(p && p->held); p->held=false; }}
struct IOService : OSObject {{
    bool inactive=false, registered=false;
    std::string property;
    unsigned updates=0;
    OSNumber deep;
    bool isInactive() const {{ return inactive; }}
    OSObject *copyProperty(const char *) {{ return &deep; }}
    void registerInterestedDriver(IOService *) {{ assert(!registered); registered=true; }}
    void deRegisterInterestedDriver(IOService *) {{ assert(registered); registered=false; }}
    void setProperty(std::string key, const char *s) {{
        if (key=="PCI-PM L1.2 last sleep") {{ property=s; ++updates; }}
    }}
}};
static IOService root;
static IOService *getPMRootDomain() {{ return &root; }}
static unsigned ms;
struct IOTimerEventSource {{
    unsigned due=0;
    bool removed=false, fail=false;
    int setTimeoutMS(unsigned delay) {{ assert(!removed); if(fail) return -1; due=ms+delay; return 0; }}
    void cancelTimeout() {{ due=0; }}
}};
struct IOWorkLoop {{
    void removeEventSource(IOTimerEventSource *t) {{ assert(!t->due); t->removed=true; }}
}};
constexpr int PM=0x44, LINK=0x90, CAP=0x104, CTL1=0x108, CTL2=0x10c;
struct Bus {{
    unsigned writes=0, drop=0, badReadback=0, reads=0;
    std::vector<int> order;
}};
struct IOPCIDevice : IOService {{
    Bus &bus;
    bool rp;
    unsigned id, cap, c1=0, c2=0, pm=0;
    int invalid=-1, readback=-1, transientPM=0;
    IOPCIDevice(Bus &b, bool port): bus(b), rp(port), id(rp?0x7eca8086:0x501715b7),
        cap(rp?0x00293c3f:0x00092017) {{}}
    uint8_t configRead8(int off) {{ ++bus.reads; assert(off==0x19 || off==0x0e); return rp?1:0; }}
    uint16_t configRead16(int off) {{
        ++bus.reads;
        if(off==invalid) return 0xffff;
        if(off==PM) {{ if(transientPM>0 && !--transientPM) return 3; return pm; }}
        if(off==LINK) return 2;
        if(off==LINK+2) return 0;
        assert(off==0xa8); return 0x400;
    }}
    uint32_t configRead32(int off) {{
        ++bus.reads;
        if(off==readback) {{ readback=-1; return ~0u; }}
        if(off==invalid) return ~0u;
        if(off==0) return id;
        if(off==CAP) return cap;
        assert(off==CTL1 || off==CTL2);
        return off==CTL1?c1:c2;
    }}
    void configWrite32(int off, unsigned val) {{
        assert(!inactive && !pm && (off==CTL1 || off==CTL2));
        bus.order.push_back((rp?100:200)+(off==CTL1?1:2));
        if(++bus.writes!=bus.drop) (off==CTL1?c1:c2)=val;
        if(bus.writes==bus.badReadback) readback=off;
    }}
}};
struct S0ixStandby : IOService {{
    unsigned cpuModel=0xaa, sleepCount=0;
    bool pendingPublish=false, gpuMMIO=false, dispLate=false;
    IOTimerEventSource *publishTimer=nullptr;
    IOWorkLoop *workLoop=nullptr;
    static constexpr uint32_t kMaxPci = 64;
    struct PciRec {{
        IOPCIDevice *dev;
        uint16_t vid, did, pmcsr, lnkCtl, devCtl2, pmSleep, lnkCtlSleep;
        uint8_t bus, slot, fn, portType;
        UInt8 pcieCap, pmCap;
        uint16_t l1ssCap, ltrCap;
        uint32_t lnkCap, devCap2, l1ssCapReg, l1ssCtl1, l1ssCtl2, ltrMax, l1ssCtl1Sleep, l1ssCtl2Sleep;
        bool valid, sleepValid, client;
    }};
    PciRec pci[kMaxPci] {{}};
    uint32_t pciCount {{0}};
    bool pciDump {{false}}, pciScanned {{false}};
    struct {{ unsigned sleepCount = 0; }} snap;
{members}
    IOReturn powerStateWillChangeTo(IOPMPowerFlags,unsigned long,IOService *);
    IOReturn powerStateDidChangeTo(IOPMPowerFlags,unsigned long,IOService *);
    void sleepAction() {{
{sleep_blk}
    }}
    void wakeAction() {{
        ++sleepCount;
        snap.sleepCount = sleepCount;
{wake_blk}
        pendingPublish = true;
        if (publishTimer) publishTimer->setTimeoutMS(500);
    }}
    void publish() {{
        if (!pendingPublish) return;
        pendingPublish = false;
        if (ep12) l12Publish();
    }}
    static void publishTimerFired(OSObject *owner, IOTimerEventSource *sender) {{
        S0ixStandby *self = OSDynamicCast(S0ixStandby, owner);
        if (!self) return;
        if (self->pendingPublish) {{
            self->publish();
            if (self->gpuMMIO && sender) {{ self->dispLate = true; sender->setTimeoutMS(15000); }}
        }} else if (self->dispLate) {{
            self->dispLate = false;
        }}
    }}
}};
{pci_body}
{pm_cb}
{timer_fn}
struct Rig : S0ixStandby {{
    Bus bus;
    IOPCIDevice port{{bus,true}}, ep{{bus,false}};
    IOLock lock;
    IOWorkLoop loop;
    IOTimerEventSource timer, normal;
    Rig() {{
        ms=0; logLine.clear();
        l12Lock=&lock; workLoop=&loop; publishTimer=&normal; l12Timer=&timer;
        l12NoClkPM=true;
        for (auto d : {{&port,&ep}}) {{
            auto &r=pci[pciCount++];
            r.dev=d; r.valid=true; r.pmCap=0x40; r.pcieCap=0x80;
            r.l1ssCap=0x100; r.l1ssCapReg=d->cap;
            r.vid=d->id; r.did=d->id>>16; r.devCtl2=0x400;
            if(d->rp) {{ r.portType=4; r.slot=6; }} else r.bus=1;
        }}
        l12Setup();
        assert(root.registered && ep.registered && ep12 && port12);
    }}
    ~Rig() {{
        if(!l12Stopping) l12Stop();
        assert(!lock.held && !ep.registered && !root.registered && timer.removed);
    }}
    void begin() {{
        powerStateWillChangeTo(kIOPMSleepCapability,0,&root);
        powerStateWillChangeTo(0,kIOPCIDeviceOffState,&ep);
    }}
    void cycle() {{ begin(); sleepAction(); wakeAction(); }}
    void on() {{ powerStateDidChangeTo(0,kIOPCIDeviceOnState,&ep); }}
    void advance(unsigned delta) {{
        unsigned end=ms+delta;
        while(true) {{
            unsigned next=std::min(timer.due?timer.due:~0u,normal.due?normal.due:~0u);
            if(next>end) break;
            assert(next>ms); ms=next;
            if(normal.due==ms) {{ normal.due=0; publishTimerFired(this,&normal); }}
            if(timer.due==ms) {{ timer.due=0; l12TimerFired(this,&timer); }}
        }}
        ms=end;
    }}
    void clean() {{ assert(!l12Owned && !port.c1 && !ep.c1 && !port.c2 && !ep.c2); }}
    void has(const char *text) {{
        if(property.find(text)==std::string::npos) {{
            fprintf(stderr,"Missing %s in %s\\n",text,property.c_str()); std::abort();
        }}
    }}
}};
int main() {{
    // 1. Runtime Off/Doze pauses retries without config access until On
    for (auto state : {{kIOPCIDeviceOffState, kIOPCIDeviceDozeState}}) {{
        Rig r; r.begin();
        unsigned beforeSleep=r.bus.reads;
        r.sleepAction(); r.wakeAction();
        assert(!r.l12EpOn && r.bus.reads==beforeSleep && r.bus.writes==6);
        r.ep.pm=3; r.on(); r.advance(100);
        assert(r.l12Owned && r.l12Retries==1 && r.timer.due);
        r.ep.pm=0;
        unsigned reads=r.bus.reads, writes=r.bus.writes;
        r.powerStateWillChangeTo(0,state,&r.ep);
        r.l12TimerFired(&r,&r.timer);
        r.advance(500);
        assert(r.bus.reads==reads && r.bus.writes==writes && !r.timer.due && !r.l12TimerGen && r.l12Owned);
        r.on(); r.clean(); r.advance(10);
        assert(r.l12EpOn && !r.l12Retries);
        r.has("restore: D0 restored");
    }}
    // 2. Simultaneous dropped write + all-ones readback at step 8 restores both original images
    {{
        Rig r;
        r.port.c1=0x1200; r.ep.c1=0x3400; r.port.c2=0x10; r.ep.c2=0x20;
        r.cycle();
        r.bus.drop=r.bus.badReadback=8;
        r.on();
        assert(r.bus.writes==8 && (r.port.c1&1) && !(r.ep.c1&1) && r.l12Owned && r.timer.due);
        assert(std::string(r.l12Last.recovery)=="restore interrupted");
        r.advance(100);
        assert(!r.l12Owned && !r.timer.due && r.port.c1==r.original.rp.c1 && r.ep.c1==r.original.ep.c1);
        assert(logLine.find("foreign config")==std::string::npos);
        r.advance(400); r.has("restore: D0 restored");
    }}
    // 3. Delayed D0 (>500ms) + transient D0 retry + second sleep cycle
    {{
        Rig r; r.cycle(); r.ep.pm=3; r.on();
        r.advance(550); r.has("restore: pending D0");
        assert(r.bus.writes==6 && r.l12Retries==5);
        r.ep.pm=0; r.advance(50); r.clean(); r.has("restore: D0 restored");
        r.cycle(); assert(r.l12Owned && r.l12Last.sleepGen==2);
        r.on(); r.advance(500); r.clean(); r.has("#2 D0 verified"); r.has("restore: D0 restored");
    }}
    // 4. Foreign RP/EP release allows next sleep cleanly
    for(bool rp : {{false,true}}) {{
        Rig r; r.cycle(); r.port.c1=r.ep.c1=0;
        auto &other=rp?r.port:r.ep; other.c2=0x80;
        r.on(); assert(!r.l12Owned && r.bus.writes==6 && other.c2==0x80);
        r.advance(500); r.has("foreign config, released");
        r.cycle(); assert(r.l12Owned); r.on(); r.advance(500); r.has("#2 D0 verified");
    }}
    // 5. Exact 15-retry exhaustion stops cleanly without blind writes
    {{
        Rig r; r.cycle(); r.ep.pm=3; r.on();
        for(unsigned i=1;i<=15;i++) {{ r.on(); r.advance(100); assert(r.l12Retries==i && r.bus.writes==6); }}
        r.has("D0 retry exhausted");
        unsigned reads=r.bus.reads; r.ep.pm=0; r.on(); r.advance(5000);
        assert(r.l12Owned && !r.timer.due && r.bus.reads==reads);
    }}
    // 6. All 12 apply/restore single-step dropped writes and bad readbacks
    for(bool drop : {{true,false}}) for(unsigned step=1;step<=12;step++) {{
        Rig r; (drop?r.bus.drop:r.bus.badReadback)=step;
        r.cycle();
        if(step<=6) {{ assert(std::string(r.l12Last.result)=="D0 transaction interrupted"); r.clean(); }}
        else {{ r.on(); assert(r.l12Owned && std::string(r.l12Last.recovery)=="restore interrupted"); r.advance(100); r.clean(); }}
        r.advance(500); r.has("restore: D0 restored");
    }}
    // 7. Rapid cycles and prior owner isolation + stop() drain
    {{
        Rig r; r.cycle(); r.ep.pm=3; r.on(); r.advance(10); r.ep.pm=0;
        r.cycle(); r.advance(100); assert(r.l12Owned && r.bus.writes==6);
        r.on(); r.clean(); r.advance(500); r.has("#2 prior restore pending"); r.has("restore: n/a");
        r.cycle(); r.on(); r.advance(500); r.has("#3 D0 verified");
    }}
    {{
        Rig r; r.cycle(); r.ep.pm=3; r.on(); assert(r.timer.due);
        r.l12Stop(); r.ep.pm=0; unsigned reads=r.bus.reads;
        r.on(); r.l12TimerFired(&r,&r.timer);
        assert(r.bus.reads==reads && !r.timer.due && !r.ep12 && !r.l12Root);
    }}
    puts("PASS: S0ix L1.2 recovery state machine (runtime Off/Doze pause, step-8 double fault, retries, foreign release, cycles, stop)");
    return 0;
}}
"""
        out = run_native("s0ix_l12_recovery", src, "cpp", ["-std=c++17", "-fsanitize=address,undefined", "-Wall", "-Werror"])
        self.assertIn("PASS: S0ix L1.2 recovery state machine", out)


if __name__ == "__main__":
    unittest.main()
