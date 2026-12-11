#!/bin/bash
# Deterministic regression test for VoodooI2CHID-glitch-guard.patch dual 30B (GXTP7863) / 40B (GXTP5100) support.
set -euo pipefail
export LC_ALL=C

HERE="$(cd "$(dirname "$0")/../subsystems/input/touchpad" && pwd)"
python3 - "$HERE/VoodooI2CHID-glitch-guard.patch" <<'PY'
import hashlib, os, pathlib, re, shutil, subprocess, sys, tempfile

patch = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
def extract_added(target):
    out, active = [], False
    for l in patch.splitlines():
        if l.startswith("diff --git "):
            active = l.startswith(f"diff --git a/{target} ")
            continue
        if active and l.startswith("+") and not l.startswith("+++"):
            out.append(l[1:])
    return "\n".join(out)

hpp, dev, drv = (extract_added(f"VoodooI2CHID/{n}") for n in ("VoodooI2CHIDDevice.hpp", "VoodooI2CHIDDevice.cpp", "VoodooI2CMultitouchHIDEventDriver.cpp"))
m_layout = re.search(r"struct VoodooI2CPtpLayout \{.*?\n\};.*?static inline bool voodooPtpLayoutForHidLen\(.*?\n\}", hpp, re.S)
m_vote = re.search(r"static inline bool voodooShouldVote\(.*?\n\}", hpp, re.S)
m_glitch = re.search(r"bool VoodooI2CHIDDevice::glitchSuspicious\(.*?\n\}\n\nvoid VoodooI2CHIDDevice::glitchAccept\(.*?\n\}\n.*?\nbool VoodooI2CHIDDevice::glitchSimilar\(.*?\n\}", dev, re.S)
m_fresh = re.search(r"bool fresh = true;.*?tr_had_input = active;\n        \}", drv, re.S)
m_dup = re.search(r"bool dup = tr_frames > 1 .*?;\n            tr_scan = scan;\n            memcpy\(tr_prev, b, lay\.hid_len\);", drv, re.S)
assert all([m_layout, m_vote, m_glitch, m_fresh, m_dup])
assert re.search(r"if \(last_multi_touch_event == 0\) \{\n-\s*interrupt_simulator->setTimeoutMS\(INTERRUPT_SIMULATOR_TIMEOUT\);\n\+\s*interrupt_simulator->setTimeoutMS\(idle_ms\);", patch)
assert "UInt8 r1[72] = {0};" in dev and "IOLock* lk = hid_lock;" in drv
assert 'PE_parse_boot_argn("-vi2c-force-vote"' in dev
assert "voodooShouldVote(interrupt_simulator != NULL, vote_off != 0, force_vote != 0)" in dev

src_text = f"""#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
typedef uint8_t UInt8; typedef uint16_t UInt16; typedef uint32_t UInt32; typedef int16_t SInt16;
{m_layout.group(0)}
{m_vote.group(0)}
struct VoodooI2CHIDDevice {{
    bool gl_seen[16] = {{false}}; UInt16 gl_x[16] = {{0}}, gl_y[16] = {{0}}; UInt32 gl_step = 160;
    bool glitchSuspicious(const UInt8* r, const VoodooI2CPtpLayout& lay);
    void glitchAccept(const UInt8* r, const VoodooI2CPtpLayout& lay);
    bool glitchSimilar(const UInt8* a, const UInt8* b, const VoodooI2CPtpLayout& lay);
}};
{m_glitch.group(0)}
struct MockReport {{ const UInt8* ptr; UInt32 len; UInt32 getLength() const {{ return len; }} void readBytes(UInt32 off, void* dst, UInt32 n) const {{ memcpy(dst, ptr + off, n); }} }};
struct PadTracker : VoodooI2CHIDDevice {{
    UInt32 tr_frames = 0; UInt8 tr_prev[40] = {{0}}; UInt16 tr_scan = 0; bool tr_had_input = false, dup_off = false;
    bool processHidFrame(const UInt8* buf, UInt32 len, bool* out_fresh, bool* out_dup, int* out_tips, int* out_mismatch) {{
        MockReport rep{{buf, len}}; MockReport* report = &rep; UInt32 report_id = buf[0];
        if (report_id != 4) return false;
        {m_fresh.group(0)}
        if (!voodooPtpLayoutForHidLen(len, &lay)) return false;
        UInt8 b[40]; report->readBytes(0, b, lay.hid_len); tr_frames++;
        int tips = 0; for (int f = 0; f < 5; f++) if ((b[1 + f * lay.stride] >> 1) & 1) tips++;
        UInt16 scan = b[lay.scan_off] | (b[lay.scan_off + 1] << 8);
        {m_dup.group(0)}
        *out_fresh = fresh; *out_dup = dup; *out_tips = tips; *out_mismatch = (tips != b[lay.count_off]) ? 1 : 0; return true;
    }}
}};
static void encodeSlot(UInt8* p, const VoodooI2CPtpLayout& lay, int f, int id, bool tip, UInt16 x, UInt16 y) {{
    UInt8* q = p + 1 + f * lay.stride; q[0] = (UInt8)((id << 4) | (tip ? 3 : 0)); q[1] = x & 0xFF; q[2] = x >> 8; q[3] = y & 0xFF; q[4] = y >> 8;
}}
static void encodeMeta(UInt8* p, const VoodooI2CPtpLayout& lay, UInt16 scan, UInt8 cnt, UInt8 btn) {{
    p[0] = 4; p[lay.scan_off] = scan & 0xFF; p[lay.scan_off + 1] = scan >> 8; p[lay.count_off] = cnt; p[lay.hid_len - 1] = btn;
}}
int main() {{
    VoodooI2CPtpLayout l30{{}}, l40{{}}, lx{{}};
    assert(!voodooPtpLayoutForHidLen(29, &lx));
    assert(voodooPtpLayoutForHidLen(30, &l30) && l30.hid_len == 30 && l30.stride == 5 && l30.scan_off == 26 && l30.count_off == 28);
    assert(voodooPtpLayoutForHidLen(32, &l30) && l30.hid_len == 30);
    assert(voodooPtpLayoutForHidLen(40, &l40) && l40.hid_len == 40 && l40.stride == 7 && l40.scan_off == 36 && l40.count_off == 38);
    assert(voodooPtpLayoutForHidLen(42, &l40) && l40.hid_len == 40);
    {{
        PadTracker pt; UInt8 f1[32] = {{0}}; f1[30] = 0xAA; f1[31] = 0x55; encodeMeta(f1, l30, 100, 0, 0);
        bool fresh = false, dup = false; int tips = -1, mis = -1;
        assert(pt.processHidFrame(f1, 32, &fresh, &dup, &tips, &mis) && fresh && !dup && tips == 0 && mis == 0);
        f1[30] = 0x11; f1[31] = 0x22; assert(pt.processHidFrame(f1, 32, &fresh, &dup, &tips, &mis) && !fresh && dup && mis == 0);
        encodeMeta(f1, l30, 105, 0, 0); assert(pt.processHidFrame(f1, 32, &fresh, &dup, &tips, &mis) && !fresh && !dup && mis == 0);
        UInt8 f2[32] = {{0}}; encodeMeta(f2, l30, 110, 2, 0); encodeSlot(f2, l30, 0, 0, true, 1200, 900); encodeSlot(f2, l30, 1, 1, true, 1800, 1000);
        assert(pt.processHidFrame(f2, 32, &fresh, &dup, &tips, &mis) && fresh && !dup && tips == 2 && mis == 0 && !pt.glitchSuspicious(f2, l30));
        pt.glitchAccept(f2, l30);
        UInt8 glitch[32] = {{0}}; encodeMeta(glitch, l30, 116, 2, 0); encodeSlot(glitch, l30, 0, 0, true, 1205, 905); encodeSlot(glitch, l30, 1, 1, true, 1800 & 0xFF, 1000);
        assert(pt.glitchSuspicious(glitch, l30) && !pt.glitchSimilar(glitch, f2, l30));
        UInt8 lift[32] = {{0}}; encodeMeta(lift, l30, 120, 0, 0); assert(pt.processHidFrame(lift, 32, &fresh, &dup, &tips, &mis) && fresh && !dup && tips == 0);
        pt.glitchAccept(lift, l30);
        encodeMeta(lift, l30, 126, 0, 0); assert(pt.processHidFrame(lift, 32, &fresh, &dup, &tips, &mis) && !fresh);
    }}
    {{
        // Issue #22: expire lifted contact ID before reuse while preserving active ID 0 across empty slots
        PadTracker pt;
        UInt8 both[32] = {{0}}; encodeMeta(both, l30, 400, 2, 0);
        encodeSlot(both, l30, 0, 0, true, 1200, 900);
        encodeSlot(both, l30, 1, 1, true, 1000, 1000);
        assert(!pt.glitchSuspicious(both, l30));
        pt.glitchAccept(both, l30);

        // Lift ID 1 while ID 0 stays down (PTP lift-off frame: cnt=2, slot 1 tip=0; slots 2..4 empty)
        UInt8 lift1[32] = {{0}}; encodeMeta(lift1, l30, 406, 2, 0);
        encodeSlot(lift1, l30, 0, 0, true, 1205, 902);
        encodeSlot(lift1, l30, 1, 1, false, 1000, 1000);
        assert(!pt.glitchSuspicious(lift1, l30));
        pt.glitchAccept(lift1, l30);
        assert(pt.gl_seen[0] && !pt.gl_seen[1]);

        // Empty slot 0 with still-active ID 0 in slot 1 must not erase ID 0
        UInt8 slot1_id0[32] = {{0}}; encodeMeta(slot1_id0, l30, 412, 1, 0);
        encodeSlot(slot1_id0, l30, 1, 0, true, 1210, 904);
        assert(!pt.glitchSuspicious(slot1_id0, l30));
        pt.glitchAccept(slot1_id0, l30);
        assert(pt.gl_seen[0] && !pt.gl_seen[1]);

        // Corrupt jump on continuously active ID 0 must still be rejected
        UInt8 bad_id0[32] = {{0}}; encodeMeta(bad_id0, l30, 418, 1, 0);
        encodeSlot(bad_id0, l30, 0, 0, true, 1210 & 0xFF, 904);
        assert(pt.glitchSuspicious(bad_id0, l30));

        // Reuse ID 1 at x=1600 while ID 0 stays down: must NOT be flagged suspicious
        UInt8 reuse1[32] = {{0}}; encodeMeta(reuse1, l30, 424, 2, 0);
        encodeSlot(reuse1, l30, 0, 0, true, 1215, 905);
        encodeSlot(reuse1, l30, 1, 1, true, 1600, 1000);
        assert(!pt.glitchSuspicious(reuse1, l30));
        pt.glitchAccept(reuse1, l30);
        assert(pt.gl_seen[0] && pt.gl_seen[1]);

        // Once reused ID 1 is continuously active, a corrupt jump on ID 1 IS rejected
        UInt8 bad_id1[32] = {{0}}; encodeMeta(bad_id1, l30, 430, 2, 0);
        encodeSlot(bad_id1, l30, 0, 0, true, 1218, 906);
        encodeSlot(bad_id1, l30, 1, 1, true, 1600 & 0xFF, 1000);
        assert(pt.glitchSuspicious(bad_id1, l30));

        // Partial multi-report (>5 contacts or cnt==0 continuation) must not drop tracked ID 0
        UInt8 cont[32] = {{0}}; encodeMeta(cont, l30, 436, 0, 0);
        encodeSlot(cont, l30, 0, 2, true, 2000, 1100);
        pt.glitchAccept(cont, l30);
        assert(pt.gl_seen[0] && pt.gl_seen[1] && pt.gl_seen[2]);
    }}
    {{
        PadTracker pt; UInt8 f[42] = {{0}}; encodeMeta(f, l40, 200, 1, 0); encodeSlot(f, l40, 2, 3, true, 2100, 1100);
        bool fresh = false, dup = false; int tips = -1, mis = -1;
        assert(pt.processHidFrame(f, 42, &fresh, &dup, &tips, &mis) && fresh && !dup && tips == 1 && mis == 0);
        pt.glitchAccept(f, l40);
        UInt8 fd[42] = {{0}}; memcpy(fd, f, 40); assert(pt.processHidFrame(fd, 42, &fresh, &dup, &tips, &mis) && !fresh && dup);
        encodeSlot(fd, l40, 2, 3, true, 2100 & 0xFF, 1100); assert(pt.glitchSuspicious(fd, l40));
    }}
    // GPIO IRQ single-read fastpath vs polling vote gating
    assert(!voodooShouldVote(false, false, false)); // GPIO IRQ default: skip vote loop
    assert(voodooShouldVote(false, false, true));   // GPIO IRQ + -vi2c-force-vote: run vote loop
    assert(!voodooShouldVote(false, true, true));   // -vi2c-no-vote always wins
    assert(voodooShouldVote(true, false, false));   // Polling mode default: run vote loop
    assert(!voodooShouldVote(true, true, false));   // Polling mode + -vi2c-no-vote: skip vote loop
    {{
        // End-to-end simulation of getInputReport() read counts in GPIO IRQ vs polling mode
        auto run_frame = [](PadTracker& pt, bool is_polling, bool vote_off, bool force_vote,
                            const UInt8 frames[3][32], int& read_calls, bool& dropped) {{
            read_calls = 0; dropped = false;
            UInt8 report[32] = {{0}};
            memcpy(report, frames[read_calls++], 32);
            VoodooI2CPtpLayout lay{{}};
            UInt32 sz = report[0] | (report[1] << 8);
            assert(sz == 32 && report[2] == 4 && voodooPtpLayoutForHidLen(sz - 2, &lay));
            int tries = 0;
            bool bad = pt.glitchSuspicious(report + 2, lay);
            UInt8 r1[72] = {{0}};
            memcpy(r1, report, sz);
            while (bad && tries < 2) {{
                tries++;
                memcpy(report, frames[read_calls++], 32);
                bad = pt.glitchSuspicious(report + 2, lay);
                if (bad && pt.glitchSimilar(r1 + 2, report + 2, lay)) bad = false;
            }}
            if (bad) {{ dropped = true; return; }}
            const UInt8* p = report + 2;
            bool tip_down = false;
            for (int f = 0; f < 5; f++) if ((p[1 + f * lay.stride] >> 1) & 1) tip_down = true;
            if (voodooShouldVote(is_polling, vote_off, force_vote) && tip_down) {{
                UInt8 r2[32] = {{0}};
                memcpy(r2, frames[read_calls++], 32);
                if (memcmp(p, r2 + 2, lay.hid_len) != 0) {{
                    UInt8 r3[32] = {{0}};
                    memcpy(r3, frames[read_calls++], 32);
                    if (memcmp(p, r3 + 2, lay.hid_len) != 0 && memcmp(r2 + 2, r3 + 2, lay.hid_len) != 0) {{
                        dropped = true; return;
                    }}
                }}
            }}
            pt.glitchAccept(report + 2, lay);
        }};
        UInt8 clean[3][32] = {{}};
        for (int i = 0; i < 3; i++) {{
            clean[i][0] = 32; clean[i][1] = 0;
            encodeMeta(clean[i] + 2, l30, 300, 1, 0);
            encodeSlot(clean[i] + 2, l30, 0, 0, true, 1500, 900);
        }}
        // 1) GPIO IRQ mode: single readI2C() on clean frame, glitch-guard still active on corrupted jump
        PadTracker irq_pt; int reads = 0; bool dropped = false;
        run_frame(irq_pt, false, false, false, clean, reads, dropped);
        assert(!dropped && reads == 1);
        UInt8 bad_frames[3][32] = {{}};
        for (int i = 0; i < 3; i++) {{
            bad_frames[i][0] = 32; bad_frames[i][1] = 0;
            encodeMeta(bad_frames[i] + 2, l30, 306, 1, 0);
            encodeSlot(bad_frames[i] + 2, l30, 0, 0, true, (UInt16)((1500 & 0xFF) + i * 200), 900);
        }}
        run_frame(irq_pt, false, false, false, bad_frames, reads, dropped);
        assert(dropped && reads == 3);
        // 2) GPIO IRQ mode with -vi2c-force-vote: runs 2-read vote
        PadTracker force_pt;
        run_frame(force_pt, false, false, true, clean, reads, dropped);
        assert(!dropped && reads == 2);
        // 3) Polling mode: runs 2-read vote (3 on mismatch)
        PadTracker poll_pt;
        run_frame(poll_pt, true, false, false, clean, reads, dropped);
        assert(!dropped && reads == 2);
        UInt8 mismatch[3][32] = {{}};
        memcpy(mismatch, clean, sizeof(clean));
        encodeSlot(mismatch[1] + 2, l30, 0, 0, true, 1505, 900); // r2 differs, r3 confirms r1
        run_frame(poll_pt, true, false, false, mismatch, reads, dropped);
        assert(!dropped && reads == 3);
    }}
    puts("PASS: 30B (GXTP7863) + 40B (GXTP5100) PTP layout, glitch-guard, GPIO-IRQ vote fastpath & idle-backoff");
    return 0;
}}"""
cache = pathlib.Path(os.environ.get("FLMH_TEST_CACHE", f"/tmp/flmh-test-cache-{os.getuid()}"))
cache.mkdir(parents=True, exist_ok=True)
cxx = shutil.which("clang++") or "clang++"
exe = cache / f"ptp_{hashlib.sha256(src_text.encode()).hexdigest()[:24]}"
if not exe.is_file():
    with tempfile.TemporaryDirectory(prefix="vi2c-ptp-") as td:
        cpp, tmp_exe = pathlib.Path(td) / "t.cpp", pathlib.Path(td) / "t"
        cpp.write_text(src_text, encoding="utf-8")
        subprocess.run([cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(tmp_exe)], check=True)
        os.replace(tmp_exe, exe)
subprocess.run([str(exe)], check=True)
PY
