#!/usr/bin/env python3
"""Compile the pinned TC2 hook with synthetic VBT, clock and MMIO. No live GPU."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform/tools"))


def fixture(tmp, pins):
    import upstream_canary as uc
    targets = uc.load_targets(json.loads(uc.MANIFEST.read_text()))
    trees = {}
    for target in targets:
        name = target["upstream"]
        if name not in ("wtl_nvidia_gfx_core", "drm_kmod"):
            continue
        result = uc.run_target(target, tmp, ROOT, pins=pins)
        if result["error"] or any(p["status"] != "ok" for p in result["patches"]):
            raise RuntimeError(result)
        trees[name], = tmp.glob(".canary-" + target["name"] + "-????????")
    core = trees["wtl_nvidia_gfx_core"]
    drm = trees["drm_kmod"] / "drivers/gpu/drm/i915"
    hook = core / "gpu/xkpi/src/i915/xg_display_hook.c"
    code = hook.read_text()
    sections = re.findall(r"^#ifndef XG_OMIT_TC2_PROBE\n(.*?)^#endif\n", code, re.M | re.S)
    body, tail = sections
    # The entire original hook (including both fastset paths) must survive verbatim.
    baseline = re.sub(r"^#ifndef XG_OMIT_TC2_PROBE\n.*?^#endif\n\n?", "", code, flags=re.M | re.S)
    patch = ROOT / "subsystems/display-kms/patches/slices/43-kernel-tc2-probe.patch"
    paths = subprocess.check_output(["git", "apply", "--numstat", str(patch)], cwd=core, text=True)
    if [row.split("\t")[-1] for row in paths.splitlines()] != [hook.relative_to(core).as_posix()]:
        raise AssertionError("TC2 must stay in the display hook")
    subprocess.run(["git", "apply", "-R", str(patch)], cwd=core, check=True)
    if hook.read_text() != baseline or not code.endswith(tail + "#endif\n}\n"):
        raise AssertionError("changed eDP path or misplaced probe")
    if not (code.rindex("xg_kms_try_fastset(") < code.rindex("WRITE_ONCE(gXgKmsModesReady, 1)")
            < code.rindex("xg_display_kms_dump(display)") < code.index(tail)):
        raise AssertionError("probe before handoff")

    def part(start, end):
        pos = code.index(start)
        return code[pos:code.index(end, pos)]

    regs = ""
    for path in ("i915_reg.h", "display/intel_cx0_phy_regs.h", "display/intel_dp_aux_regs.h"):
        for line in (drm / path).read_text().splitlines():
            if re.match(r"#define\s+(?:XELPDP_|SDE_TC_|TCSS_DDI_STATUS_|DP_AUX_CH_CTL_)\w+"
                        r"(?:\(\w+\))?\s+REG_(?:BIT|GENMASK|FIELD_PREP)\(", line):
                regs += line + "\n"
    return (ENV + regs + BUS
            + part("#define XG_KMS_TIMING_TAG", "typedef void (*xg_kms_vblank_proc)")
            + part("static unsigned int\nxg_kms_vbt_u8", "/*\n * ===")
            + part("#define XG_AUX_NATIVE_READ", "#define XG_DDC_SEGMENT_ADDR")
            + part("static int\nxg_edid_block_ok", "int\nxg_display_aux_probe")
            + re.sub(r'^#include .*$', '', body, flags=re.M)
            + "\nstatic void after_dump(struct intel_display *display) {\n" + tail + "}\n" + CASES)


ENV = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint32_t u32, i915_reg_t;
typedef uint64_t u64;
typedef uint8_t u8;
#define BIT(n) (1U << (n))
#define REG_BIT BIT
#define REG_GENMASK(h,l) ((~0U << (l)) & (~0U >> (31-(h))))
#define REG_FIELD_GET(m,v) (((v)&(m)) >> __builtin_ctz(m))
#define REG_FIELD_PREP(m,v) (((u32)(v) << __builtin_ctz(m)) & (m))
#define noinline __attribute__((noinline))
enum { PORT_TC2=6, PHY_G=6, TC_PORT_2=1, HPD_PORT_TC2=1, AUX_CH_USBC2=6 };
#define _HPD_PIN_TC(p) (p)
enum { PICAINTERRUPT_ISR, SDEISR, HOT, IOM, BUF, CTL, DATA };
#define XELPDP_PORT_HOTPLUG_CTL(p) (assert((p)==HPD_PORT_TC2), HOT)
#define TCSS_DDI_STATUS(p) (assert((p)==TC_PORT_2), IOM)
#define XELPDP_PORT_BUF_CTL1(d,p) (assert((p)==PORT_TC2), BUF)
#define XELPDP_DP_AUX_CH_CTL(d,c) (assert((c)==AUX_CH_USBC2), CTL)
#define XELPDP_DP_AUX_CH_DATA(d,c,i) (assert((c)==AUX_CH_USBC2 && (i)<5), DATA+(i))
struct drm_i915_private { bool mtl; };
struct intel_display { struct drm_i915_private *drm; unsigned ver, port_mask; };
static struct drm_i915_private gpu;
static struct intel_display panel, other, *gXgKmsDisplay, *gXgAuxDisplay;
static int gXgKmsCommitted, gXgKmsLastCommitRet, gXgChildCount;
static unsigned gXgChildSize, gXgChildStride;
static u8 gXgChildData[120], base[128];
static bool hti, irq, preempt;
#define to_i915(d) (d)
#define IS_METEORLAKE(i) ((i)->mtl)
#define DISPLAY_VER(d) ((d)->ver)
#define DISPLAY_RUNTIME_INFO(d) (d)
#define intel_hti_uses_phy(d,p) (assert((p)==PHY_G), hti)
#define preemption_enabled() preempt
#define ml_get_interrupts_enabled() irq
static int arg, parses, reads, writes, sends, stops, cases, late_delay, delay, fail_at;
static u64 now, idle_at;
static char logbuf[512];
static u32 reg[DATA+5];
enum fault { GOOD, NACK, DEFER, SHORT, STUCK, HW_TIMEOUT, RX, LOST, UNOWNED, NOT_READY, WELL_OFF, UNPLUG, BAD_REV };
static enum fault fault;
static u64 ktime_get_ns(void) { return now; }
static void udelay(unsigned us) { now += us*1000ULL; }
int PE_parse_boot_argn(const char *key, void *value, int size) {
    assert(!strcmp(key,"xegfx_ext_tc2") && size==sizeof(int));
    parses++;
    if (arg==-1) return 0;
    memcpy(value,&arg,sizeof(arg));
    return 1;
}
static void xg_display_note(struct intel_display *d, const char *s) {
    assert(d==&panel && strlen(logbuf)+strlen(s)+2<sizeof(logbuf));
    strcat(logbuf,s); strcat(logbuf,"\n");
}
"""

BUS = r"""
#define PWR XELPDP_DP_AUX_CH_CTL_POWER_REQUEST
#define INITIAL (PWR | DP_AUX_CH_CTL_FW_SYNC_PULSE_SKL(9) | DP_AUX_CH_CTL_SYNC_PULSE_SKL(12))
#define W1C (DP_AUX_CH_CTL_DONE | DP_AUX_CH_CTL_TIME_OUT_ERROR | DP_AUX_CH_CTL_RECEIVE_ERROR)
#define BUSY DP_AUX_CH_CTL_SEND_BUSY
#define DP XELPDP_DP_ALT_HOTPLUG(HPD_PORT_TC2)
#define TBT XELPDP_TBT_HOTPLUG(HPD_PORT_TC2)
static u32 intel_de_read(struct intel_display *d, unsigned r) {
    assert(d==&panel && r<DATA+5 && ++reads<4000);
    if (r==CTL && now<idle_at) return BUSY | (reg[CTL] & ~W1C);
    return reg[r];
}
static void intel_de_write(struct intel_display *d, unsigned r, u32 val) {
    assert(d==&panel && (r==CTL || r==DATA || r==DATA+1));
    assert(!(reg[CTL]&BUSY) && (reg[CTL]&PWR));
    assert(now>=idle_at && (reg[IOM]&TCSS_DDI_STATUS_READY));
    assert((reg[BUF]&XELPDP_TCSS_POWER_STATE) && (reg[BUF]&XELPDP_TC_PHY_OWNERSHIP));
    writes++;
    if (r!=CTL) { reg[r]=val; return; }
    assert(val&PWR);
    if (!(val&BUSY)) { reg[r]=(val & ~W1C) | (reg[r] & W1C & ~val); return; }
    u32 header=reg[DATA], size=REG_FIELD_GET(DP_AUX_CH_CTL_MESSAGE_SIZE_MASK,val);
    u8 bytes[17]={0};
    unsigned n=1;
    assert(++sends<=11);
    if (sends==1) {
        assert(header==0x90000000 && size==4);  // native DPCD read
        bytes[1]=fault==BAD_REV ? 0xff : 0x14; n=2;
    } else if (sends==2) {
        assert(header==0x40005000 && size==5 && reg[DATA+1]==0);
    } else if (size==3) {
        assert(header==0x10005000 && ++stops==1);
    } else {
        assert(header==0x5000500f && size==4 && sends<=10);
        memcpy(bytes+1,base+(sends-3)*16,16); n=17;
    }
    idle_at=now+10000ULL*((sends==fail_at && late_delay)?late_delay:delay);
    if (sends==fail_at) {
        if (fault==STUCK) { reg[CTL]=BUSY|PWR; return; }
        if (fault==LOST) { reg[CTL]=0; return; }
        if (fault==UNOWNED) reg[BUF]&=~XELPDP_TC_PHY_OWNERSHIP;
        if (fault==NOT_READY) reg[IOM]=0;
        if (fault==WELL_OFF) reg[BUF]&=~XELPDP_TCSS_POWER_STATE;
        if (fault==UNPLUG) reg[PICAINTERRUPT_ISR]=0;
        if (fault==NACK || fault==DEFER) { bytes[0]=fault==NACK?0x10:0x20; n=1; }
        if (fault==SHORT) n--;
    }
    reg[CTL]=(val & ~(BUSY|W1C|DP_AUX_CH_CTL_MESSAGE_SIZE_MASK))
             |DP_AUX_CH_CTL_DONE|DP_AUX_CH_CTL_MESSAGE_SIZE(n);
    if (fault==HW_TIMEOUT) reg[CTL]|=DP_AUX_CH_CTL_TIME_OUT_ERROR;
    if (fault==RX) reg[CTL]|=DP_AUX_CH_CTL_RECEIVE_ERROR;
    memset(reg+DATA,0,5*sizeof(u32));
    for (unsigned i=0;i<n;i++) reg[DATA+i/4] |= (u32)bytes[i] << (24-i%4*8);
}
"""

CASES = r"""
static void reset(void) {
    gpu.mtl=irq=preempt=true; hti=false;
    panel=(struct intel_display){&gpu,14,BIT(PORT_TC2)};
    gXgKmsDisplay=gXgAuxDisplay=&panel;
    gXgChildCount=3; gXgChildSize=gXgChildStride=40;
    gXgKmsCommitted=arg=fail_at=1;
    gXgKmsLastCommitRet=now=parses=reads=writes=sends=stops=idle_at=late_delay=delay=0;
    logbuf[0]=0; fault=GOOD;
    const u8 children[3][40]={
        {8,0,6,0x18,[16]=10,[25]=0x40},
        {0x20,0,0xc6,0x68,[16]=15,[25]=0x70,[33]=1},
        {0x10,0,0xd2,0x60,[16]=18,[25]=0x80}
    };
    memcpy(gXgChildData,children,sizeof(children));
    memset(base,0,sizeof(base));
    memset(base+1,0xff,6); base[127]=6;
    memset(reg,0,sizeof(reg));
    reg[PICAINTERRUPT_ISR]=DP; reg[HOT]=XELPDP_DP_ALT_HOTPLUG_ENABLE;
    reg[IOM]=TCSS_DDI_STATUS_READY;
    reg[BUF]=XELPDP_TCSS_POWER_STATE|XELPDP_TC_PHY_OWNERSHIP;
    reg[CTL]=INITIAL;
}
static void check(const char *expected, int count, int stop) {
    int committed=gXgKmsCommitted, ret=gXgKmsLastCommitRet;
    struct intel_display *display=gXgKmsDisplay;
    u8 snapshot[120]; memcpy(snapshot,gXgChildData,sizeof(snapshot));
    after_dump(&panel);
    assert(gXgKmsCommitted==committed && gXgKmsLastCommitRet==ret && gXgKmsDisplay==display);
    assert(memcmp(snapshot,gXgChildData,sizeof(snapshot))==0);
    if (expected) {
        if (!strstr(logbuf,expected)) fprintf(stderr,"expected %s, got %s\n",expected,logbuf);
        assert(strstr(logbuf,expected));
        if (count!=11 || fault!=GOOD) assert(!strstr(logbuf,"base-ok"));
    } else assert(!reads && !writes && !now && !logbuf[0]);
    if (sends!=count || stops!=stop || now>30000000)
        fprintf(stderr,"%s: %d sends %d stops %llu ns\n",expected,sends,stops,(unsigned long long)now);
    assert(sends==count && stops==stop && now<=30000000);
    if (!count) assert(!writes && !now);
    if (count && fault!=STUCK && fault!=LOST && fault!=UNOWNED &&
        fault!=NOT_READY && fault!=WELL_OFF && fault!=UNPLUG)
        assert(now>=idle_at && reg[CTL]==INITIAL);
    cases++;
}
#define SKIP(change) do { reset(); change; check("platform-or-vbt-skip",0,0); assert(!reads); } while (0)
#define IDLE(change,reason) do { reset(); change; check(reason,0,0); } while (0)
int main(void) {
    for (int i=-1;i<=3;i++) if (i!=1) {
        reset(); arg=i; check(NULL,0,0); assert(parses==1);
    }
    reset(); gXgKmsCommitted=0; check(NULL,0,0); assert(!parses);
    reset(); gXgKmsCommitted=2; check(NULL,0,0); assert(!parses);
    reset(); gXgKmsLastCommitRet=-1; check(NULL,0,0); assert(!parses);
    reset(); gXgKmsDisplay=&other; check(NULL,0,0); assert(!parses);
    SKIP(gpu.mtl=false); SKIP(panel.ver=13); SKIP(panel.port_mask=0);
    SKIP(hti=true); SKIP(irq=false); SKIP(preempt=false); SKIP(gXgAuxDisplay=&other);
    SKIP(gXgChildSize=39); SKIP(gXgChildCount=2); SKIP(gXgChildData[56]=14);
    SKIP(gXgChildData[65]=0x40); SKIP(gXgChildData[73]=0); SKIP(gXgChildData[73]=3);
    SKIP(gXgChildData[42]=0); SKIP(memcpy(gXgChildData+80,gXgChildData+40,40));
    IDLE(reg[PICAINTERRUPT_ISR]=0,"no-live-hpd");
    IDLE(reg[PICAINTERRUPT_ISR]=TBT,"tunnel");
    IDLE(reg[PICAINTERRUPT_ISR]|=TBT,"ambiguous-hpd");
    IDLE(reg[BUF]|=XELPDP_PORT_BUF_IO_SELECT_TBT,"tunnel");
    IDLE(reg[IOM]=0,"not-ready"); assert(reads==5); // no IOM wait or retry
    IDLE(reg[IOM]=~0U,"invalid-mmio");
    IDLE(reg[BUF]=0,"tcss-off");
    IDLE(reg[BUF]=XELPDP_TCSS_POWER_STATE,"not-owned");
    IDLE(reg[CTL]=0,"aux-off");
    IDLE(reg[CTL]|=BUSY,"aux-unsafe");
    IDLE(reg[CTL]|=DP_AUX_CH_CTL_TBT_IO,"aux-unsafe");
    IDLE(reg[CTL]|=DP_AUX_CH_CTL_PSR_DATA_AUX_REG_SKL,"aux-unsafe");
    reset(); fault=STUCK; check("aux=timeout",1,0); assert(now==5600000 && reads<530);
    reset(); fault=HW_TIMEOUT; check("hw-timeout",1,0);
    reset(); fault=LOST; check("aux-lost",1,0);
    reset(); fault=RX; check("rx-error",1,0);
    reset(); fault=BAD_REV; check("bad-dpcd",1,0);
    reset(); fault=NACK; check("nack-or-defer",1,0);
    reset(); fault=DEFER; fail_at=3; check("nack-or-defer",4,1);
    reset(); fault=SHORT; fail_at=4; check("aux=length",5,1);
    reset(); fault=UNPLUG; fail_at=3; check("no-live-hpd",3,0);
    // 10 us per poll. Every admitted MOT must finish before STOP.
    const int timing[][2]={{100,11},{305,8},{350,7},{390,6},{400,6},{450,6}};
    for (unsigned i=0;i<sizeof(timing)/sizeof(timing[0]);i++) {
        reset(); delay=timing[i][0];
        check(delay==100?"edid=base-ok":"aux=budget",timing[i][1],1);
        assert(now>=idle_at && reg[CTL]==INITIAL && now==600000ULL+sends*delay*10000ULL);
    }
    // Last read starts at 19.8 ms and drains at 25.1 ms, after software timeout.
    reset(); delay=320; fail_at=7; late_delay=530;
    check("aux=timeout",8,1);
    assert(now==28300000 && now==idle_at && reg[CTL]==INITIAL);
    for (int at=3;at<=11;at+=8) {
        reset(); fail_at=at; fault=STUCK; check("aux=timeout",at,at==11);
        reset(); fail_at=at; fault=LOST; check("aux-lost",at,at==11);
        reset(); fail_at=at; fault=UNOWNED; check("not-owned",at,at==11);
        reset(); fail_at=at; fault=NOT_READY; check("not-ready",at,at==11);
        reset(); fail_at=at; fault=WELL_OFF; check("tcss-off",at,at==11);
    }
    reset(); base[30]++; check("bad-edid",11,1);
    reset(); base[0]++; base[127]--; check("bad-edid",11,1);
    // MTL mtl_get_port_width encodes 2/4 as 1/3. This is inherited
    // buffer state, not evidence of a negotiated lane count.
    for (int lanes=2;lanes<=4;lanes+=2) {
        reset(); reg[BUF]|=XELPDP_PORT_WIDTH(lanes-1);
        gXgChildData[63]=(lanes-1)<<6;
        check("aux=ok dpcd=14 edid=base-ok",11,1);
        assert(strstr(logbuf,lanes==2?"live=dp-alt width_code=1":"live=dp-alt width_code=3"));
    }
    printf("TC2: %d cases passed, disabled 0 MMIO, eDP unchanged, 2/4 lanes, <=30 ms virtual\n",cases);
}
"""


if __name__ == "__main__":
    if not os.getenv("FLMH_CANARY_PINS"):
        print("SKIP TC2 compiled tests (set FLMH_CANARY_PINS)")
        sys.exit(0)
    with tempfile.TemporaryDirectory(prefix="tc2-") as directory:
        tmp = Path(directory)
        program = fixture(tmp, Path(os.environ["FLMH_CANARY_PINS"]).resolve())
        exe = tmp / "tc2"
        subprocess.run(["clang", "-std=gnu11", "-O2", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                       input=program, text=True, check=True, cwd=tmp, timeout=30)
        subprocess.run([exe], check=True, cwd=tmp, timeout=5)
