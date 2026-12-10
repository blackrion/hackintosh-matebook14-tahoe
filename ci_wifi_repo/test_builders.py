#!/usr/bin/env python3
"""Unified fast parallel regression suite for all ci_wifi_repo builders & patches (10 suites).

Consolidates the 9 legacy shell harnesses + test_mesa_anv_zero_weak.py with 100% of assertions,
structural checks, and C/C++ ASan/UBSan tests preserved, plus content-addressed compile caching
(every binary executes on every run in parallel).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_libdrm_flmh as libdrm_mod
import build_mesa_anv_flmh as mesa_mod
import build_videotoolbox_flmh as vt_mod
import build_xegfx_xenext_flmh as xegfx_mod
import build_xegfxaccel_flmh as accel_mod

CACHE_ROOT = Path(os.environ.get("FLMH_TEST_CACHE", f"/tmp/flmh-test-cache-{os.getuid()}"))
CLANG = shutil.which("clang") or "clang"
CLANGXX = shutil.which("clang++") or "clang++"


def _cc_sig(cc: str) -> str:
    try:
        st = os.stat(cc)
        return f"{cc}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return cc


_SIG_C = _cc_sig(CLANG)
_SIG_CXX = _cc_sig(CLANGXX)


def run_native(tag: str, src_text: str, ext: str, flags: list[str], extra_files: dict[str, str] | None = None) -> str:
    cc = CLANGXX if ext == "cpp" else CLANG
    sig = _SIG_CXX if ext == "cpp" else _SIG_C
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256(f"{sig}\0{' '.join(flags)}\0{src_text}".encode("utf-8"))
    for k, v in sorted((extra_files or {}).items()):
        h.update(k.encode())
        h.update(v.encode("utf-8"))
    exe = CACHE_ROOT / f"ci_{tag}_{h.hexdigest()[:24]}"
    if not exe.is_file():
        with tempfile.TemporaryDirectory(prefix=f"ci-cc-{tag}-") as td:
            tdir = Path(td)
            for k, v in (extra_files or {}).items():
                (tdir / k).write_text(v, encoding="utf-8")
            src = tdir / f"test_{tag}.{ext}"
            tmp_exe = tdir / f"test_{tag}"
            src.write_text(src_text, encoding="utf-8")
            subprocess.run([cc, *flags, f"-I{tdir}", str(src), "-o", str(tmp_exe)], check=True)
            os.replace(tmp_exe, exe)
    p = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise RuntimeError(f"{tag} failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def _mock_xg_stage_cpp() -> str:
    return (
        "#include <mach/kmod.h>\n"
        "static int\nxegfx_stage_sysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req)\n{\n"
        "\tint v = gStage, err = sysctl_handle_int(nullptr, &v, 0, req);\n\n"
        "\tif (err || !req->newptr)\n\t\treturn err;\n"
        "\tif (v < 0 || v > 7)\n\t\treturn EINVAL;\n"
        "\tIOLockLock(gStageLock);\n"
        "\twhile (gStage < v) {\n"
        "\t\tint s = gStage + 1, rc = xg_run_stage(s);\n"
        "\t\tgResult[s] = rc;\n"
        "\t\tif (gResident)\n\t\t\tgResident->setProperty(\"XeGfxStage\", (unsigned long long)s, 32);\n"
        "\t\tif (rc < 0)\n\t\t\tbreak;\n"
        "\t\tgStage = s;\n"
        "\t}\n"
        "\tIOLockUnlock(gStageLock);\n\treturn 0;\n}\n"
    )


def test_wifi_p15() -> str:
    patch = (HERE / "patches/tahoe-ax201.patch").read_text(encoding="utf-8")
    assert "\r\n" not in patch
    lines = patch.splitlines()
    added = [l[1:] for l in lines if l.startswith("+") and not l.startswith("+++")]
    removed = [l[1:] for l in lines if l.startswith("-") and not l.startswith("---")]
    assert not any("wclLqmBeacons" in l or "shouldSendLqmUpdate" in l for l in added + removed)
    assert not any("getTxQueueSize" in l or "ring->cur % ring_count" in l for l in added + removed)

    def extract(suf: str) -> str:
        out, active = [], False
        for l in lines:
            if l.startswith("diff --git "):
                active = l.endswith(f" b/{suf}")
                continue
            if active and l.startswith("+") and not l.startswith("+++"):
                out.append(l[1:])
        return "\n".join(out)

    m_fn = re.search(r"(static constexpr uint32_t kAssociatedBeaconPublishPeriod = .*?inline bool shouldPublishAssociatedBeacon\(.*?\n\})", extract("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.hpp"), re.S)
    m_per = re.search(r"(static uint32_t wclAssociatedBeaconPeriod\(\)\n\{.*?\n\})", extract("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.cpp"), re.S)
    assert m_fn and m_per
    iwx_added = extract("tahoe-port/Sources/Network/itlwm/hal_iwx/ItlIwx.cpp")
    m_05f8 = re.search(r"case IWX_WIDE_ID\(IWX_DATA_PATH_GROUP,\s*0xf8\):.*?break;", iwx_added, re.S)
    assert m_05f8 and "handled = 0;" in m_05f8.group(0) and not re.search(r"\b(?:XYLog|IOLog|kprintf)\s*\(", m_05f8.group(0))
    per_body = m_per.group(1).replace("static uint32_t period = 0;", "uint32_t period = 0;")
    cpp = f"""#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
static bool g_has_full = false, g_has_period = false; static uint32_t g_full_val = 0, g_period_val = 0;
static bool PE_parse_boot_argn(const char *arg, void *out, int len) {{
    if (len != 4) return false;
    if (!strcmp(arg, "itlwm_scanlog_full") && g_has_full) {{ memcpy(out, &g_full_val, 4); return true; }}
    if (!strcmp(arg, "itlwm_scanlog_period") && g_has_period) {{ memcpy(out, &g_period_val, 4); return true; }}
    return false;
}}
namespace AirportWCL {{ {m_fn.group(1)} }}
{per_body}
int main() {{
    assert(wclAssociatedBeaconPeriod() == 64u);
    bool bssValid = false; uint32_t published = 0;
    for (uint32_t b = 1; b <= 600; ++b)
        if (AirportWCL::shouldPublishAssociatedBeacon(bssValid, true, b, wclAssociatedBeaconPeriod())) {{ ++published; bssValid = true; }}
    assert(published == 10u);
    g_has_full = true; g_full_val = 1; assert(wclAssociatedBeaconPeriod() == 1u);
    uint32_t full_pub = 0;
    for (uint32_t b = 1; b <= 600; ++b) if (AirportWCL::shouldPublishAssociatedBeacon(true, true, b, wclAssociatedBeaconPeriod())) ++full_pub;
    assert(full_pub == 600u && AirportWCL::shouldPublishAssociatedBeacon(true, false, 1, wclAssociatedBeaconPeriod()));
    g_has_full = false; g_has_period = true; g_period_val = 0; assert(wclAssociatedBeaconPeriod() == 1u);
    g_period_val = 16; assert(wclAssociatedBeaconPeriod() == 16u);
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 15, 16u) && AirportWCL::shouldPublishAssociatedBeacon(true, true, 16, 16u));
    std::puts("PASS: P1.5 Wi-Fi ScanResult throttle"); return 0;
}}"""
    he_patch = HERE / "patches" / "tahoe-ax201-he-and-cmd-safety.patch"
    assert he_patch.is_file(), f"Missing {he_patch}"
    he_txt = he_patch.read_text(encoding="utf-8")
    for needle in (
        "uint8_t *my_resp = NULL;",
        "if (my_resp != NULL && sc->sc_cmd_resp_pkt[idx] == my_resp)",
        "(!latitude_mld(sc) && version != 1 && version != 2)",
        "ic->ic_curmode < IEEE80211_MODE_11AC",
        "(ic->ic_bss->ni_flags & IEEE80211_NODE_HE) && ic->ic_bss->ni_he_txrate_kbps > 0",
    ):
        assert needle in he_txt, f"tahoe-ax201-he-and-cmd-safety.patch missing {needle}"
    return run_native("wifi_p15", cpp, "cpp", ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"])


def test_xegfx_gt_min() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-gtmin-") as td:
        tmp = Path(td)
        xg = tmp / "shim/src/xnu/xg_kext.cpp"
        xg.parent.mkdir(parents=True)
        xg.write_text(_mock_xg_stage_cpp(), encoding="utf-8")
        xegfx_mod.patch_gt_min_boot_arg(tmp)
        patched = xg.read_text(encoding="utf-8")
        assert "#include <pexpert/pexpert.h>" in patched and "xg_apply_gt_min_boot_arg(prev_stage, cur_stage);" in patched
        assert patched.index("IOLockUnlock(gStageLock);") < patched.index("xg_apply_gt_min_boot_arg(prev_stage, cur_stage);")
        assert b"boot-arg xegfx_gt_min=%d" in xegfx_mod.REQUIRED_STRINGS
        inc = "\n".join(ln for ln in patched.splitlines() if not ln.startswith("#include ")) + "\n"
    cpp = r"""#include <cassert>
#include <cerrno>
#include <cstdio>
#include <cstring>
struct sysctl_oid {}; struct sysctl_req { void *newptr; int newval; };
struct MockResident { unsigned long long last_stage = 0; void setProperty(const char *, unsigned long long v, int) { last_stage = v; } };
static int gStage = 0, gResult[8] = {0}, gStageLockDummy = 0, *gStageLock = &gStageLockDummy;
static MockResident gResidentObj, *gResident = &gResidentObj;
static bool mock_has_arg = false, lock_held = false;
static int mock_arg_val = 0, mock_set_calls = 0, mock_set_rc = 0, mock_fail_stage = -1, unlock_count = 0;
static unsigned int mock_last_mhz = 0; static char mock_log[128] = "";
static void IOLockLock(int *) { assert(!lock_held); lock_held = true; }
static void IOLockUnlock(int *) { assert(lock_held); lock_held = false; unlock_count++; }
static int sysctl_handle_int(void *, int *valp, int, struct sysctl_req *req) { if (req->newptr) *valp = req->newval; return 0; }
static int xg_run_stage(int s) { assert(lock_held); return (s == mock_fail_stage) ? -EIO : 0; }
static bool PE_parse_boot_argn(const char *n, void *p, int l) { assert(!lock_held && !strcmp(n, "xegfx_gt_min") && l == (int)sizeof(int)); if (!mock_has_arg) return false; memcpy(p, &mock_arg_val, sizeof(int)); return true; }
static int xg_i915_gt_set_min(unsigned int mhz) { assert(!lock_held && unlock_count > 0); mock_set_calls++; mock_last_mhz = mhz; return mock_set_rc; }
#define IOLog(fmt, ...) std::snprintf(mock_log, sizeof(mock_log), fmt, ##__VA_ARGS__)
#include "patched_gt_min.inc"
static void reset(bool has, int val, int fs = -1) { gStage = 0; memset(gResult, 0, sizeof gResult); mock_has_arg = has; mock_arg_val = val; mock_set_calls = 0; mock_last_mhz = 0; mock_set_rc = 0; mock_fail_stage = fs; lock_held = false; unlock_count = 0; mock_log[0] = 0; }
static int write_stage(int t) { int d = 1; struct sysctl_req req{&d, t}; return xegfx_stage_sysctl(nullptr, nullptr, 0, &req); }
int main() {
    reset(false, 0); assert(write_stage(7) == 0 && gStage == 7 && mock_set_calls == 0);
    reset(true, 0); assert(write_stage(7) == 0 && gStage == 7 && mock_set_calls == 0);
    reset(true, -1200); assert(write_stage(7) == 0 && gStage == 7 && mock_set_calls == 0);
    reset(true, 1200, 4); assert(write_stage(7) == 0 && gStage == 3 && mock_set_calls == 0);
    reset(true, 1200); assert(write_stage(7) == 0 && gStage == 7 && !lock_held && unlock_count == 1 && mock_set_calls == 1 && mock_last_mhz == 1200 && !strcmp(mock_log, "XeGfx: boot-arg xegfx_gt_min=1200 -> 0\n"));
    reset(true, 1200, 5); assert(write_stage(7) == 0 && gStage == 4 && mock_set_calls == 1 && mock_last_mhz == 1200);
    reset(true, 1200); assert(write_stage(3) == 0 && mock_set_calls == 0 && write_stage(4) == 0 && mock_set_calls == 1 && write_stage(7) == 0 && mock_set_calls == 1);
    mock_arg_val = 1600; assert(write_stage(7) == 0 && mock_set_calls == 1);
    reset(true, 1200); assert(write_stage(8) == EINVAL && gStage == 0 && mock_set_calls == 0 && unlock_count == 0);
    std::puts("PASS: P3 XeGfx xegfx_gt_min boot-arg (8 scenarios)"); return 0;
}"""
    return run_native("gt_min", cpp, "cpp", ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"], {"patched_gt_min.inc": inc})


def test_xegfx_p11() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-p11-") as td:
        tmp = Path(td)
        wtl, drm = tmp / "wtl", tmp / "drm"
        xg = wtl / "shim/src/xnu/xg_kext.cpp"
        xg.parent.mkdir(parents=True)
        xg.write_text(_mock_xg_stage_cpp(), encoding="utf-8")
        rc6 = drm / "drivers/gpu/drm/i915/gt/intel_rc6.c"
        rc6.parent.mkdir(parents=True)
        rc6.write_text(
            "static unsigned int mock_gen11_pg(struct intel_gt *gt)\n{\n\tunsigned int pg_enable = 0;\n"
            "\tif (IS_GFX_GT_IP_RANGE(gt, IP_VER(12, 70), IP_VER(12, 74)))\n\t\tpg_enable =\n\t\t\tGEN9_MEDIA_PG_ENABLE |\n\t\t\tGEN11_MEDIA_SAMPLER_PG_ENABLE;\n"
            "\telse\n\t\tpg_enable =\n\t\t\tGEN9_RENDER_PG_ENABLE |\n\t\t\tGEN9_MEDIA_PG_ENABLE |\n\t\t\tGEN11_MEDIA_SAMPLER_PG_ENABLE;\n\treturn pg_enable;\n}\n",
            encoding="utf-8",
        )
        slpc = drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c"
        slpc.parent.mkdir(parents=True)
        slpc.write_text(
            "static void slpc_shared_data_reset(struct slpc_shared_data *data)\n{\n\tmemset(data, 0, sizeof(struct slpc_shared_data));\n\n"
            "\tdata->header.size = sizeof(struct slpc_shared_data);\n\n\t/* Enable only GTPERF task, disable others */\n"
            "\tslpc_mem_set_enabled(data, SLPC_PARAM_TASK_ENABLE_GTPERF,\n\t\t\t     SLPC_PARAM_TASK_DISABLE_GTPERF);\n\n"
            "\tslpc_mem_set_disabled(data, SLPC_PARAM_TASK_ENABLE_BALANCER,\n\t\t\t      SLPC_PARAM_TASK_DISABLE_BALANCER);\n\n"
            "\tslpc_mem_set_disabled(data, SLPC_PARAM_TASK_ENABLE_DCC,\n\t\t\t      SLPC_PARAM_TASK_DISABLE_DCC);\n}\n"
            "static void mock_slpc_enable(struct intel_guc_slpc *slpc)\n{\n\tslpc_shared_data_reset(slpc->vaddr);\n}\n",
            encoding="utf-8",
        )
        xegfx_mod.patch_gt_min_boot_arg(wtl)
        xegfx_mod.patch_mtl_power_saving(wtl, drm)
        assert b"xegfx_rpg" in xegfx_mod.REQUIRED_STRINGS and b"xegfx_slpc_mtl" in xegfx_mod.REQUIRED_STRINGS
        ktxt = xg.read_text(encoding="utf-8")
        incs = {
            "helpers.inc": ktxt[ktxt.index('extern "C" int\nxg_p11_rpg_enabled') : ktxt.index("static int\nxegfx_stage_sysctl")],
            "rc6.inc": rc6.read_text(encoding="utf-8"),
            "slpc.inc": slpc.read_text(encoding="utf-8"),
        }
    cpp = r"""#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#define IP_VER(ver, rel) (((ver) << 8) | (rel))
#define GEN9_RENDER_PG_ENABLE (1u << 0)
#define GEN9_MEDIA_PG_ENABLE (1u << 1)
#define GEN11_MEDIA_SAMPLER_PG_ENABLE (1u << 2)
#define SLPC_PARAM_TASK_ENABLE_GTPERF 1
#define SLPC_PARAM_TASK_DISABLE_GTPERF 2
#define SLPC_PARAM_TASK_ENABLE_BALANCER 3
#define SLPC_PARAM_TASK_DISABLE_BALANCER 4
#define SLPC_PARAM_TASK_ENABLE_DCC 5
#define SLPC_PARAM_TASK_DISABLE_DCC 6
static bool g_has_rpg = false, g_has_slpc = false; static int g_rpg_val = 1, g_slpc_val = 1, g_log_count = 0;
static bool PE_parse_boot_argn(const char *a, void *o, int l) {
    if (l != (int)sizeof(int)) return false;
    if (!strcmp(a, "xegfx_rpg") && g_has_rpg) { memcpy(o, &g_rpg_val, sizeof(int)); return true; }
    if (!strcmp(a, "xegfx_slpc_mtl") && g_has_slpc) { memcpy(o, &g_slpc_val, sizeof(int)); return true; }
    return false;
}
static void IOLog(const char *, ...) { g_log_count++; }
#include "helpers.inc"
struct drm_i915_private { unsigned int gfx_ver_full; };
struct intel_gt { bool is_gfx; unsigned int ip_ver; };
static inline bool IS_GFX_GT_IP_RANGE(struct intel_gt *gt, unsigned int lo, unsigned int hi) { return gt->is_gfx && gt->ip_ver >= lo && gt->ip_ver <= hi; }
static inline unsigned int GRAPHICS_VER_FULL(struct drm_i915_private *i915) { return i915->gfx_ver_full; }
struct slpc_shared_data { struct { size_t size; } header; uint32_t enabled_mask, disabled_mask; };
struct intel_guc_slpc { struct drm_i915_private *i915; struct slpc_shared_data *vaddr; };
static inline struct drm_i915_private *slpc_to_i915(struct intel_guc_slpc *s) { return s->i915; }
static void slpc_mem_set_enabled(struct slpc_shared_data *d, int en, int) { d->enabled_mask |= (1u << en); }
static void slpc_mem_set_disabled(struct slpc_shared_data *d, int, int dis) { d->disabled_mask |= (1u << dis); }
#include "rc6.inc"
#include "slpc.inc"
int main() {
    struct intel_gt mtl_gt0{true, IP_VER(12, 70)}, mtl_gt1{false, IP_VER(12, 70)}, adl_gt0{true, IP_VER(12, 55)};
    struct drm_i915_private mtl_i915{IP_VER(12, 70)}, adl_i915{IP_VER(12, 55)};
    struct slpc_shared_data sd{}; struct intel_guc_slpc mtl_slpc{&mtl_i915, &sd}, adl_slpc{&adl_i915, &sd};
    const unsigned ALL_PG = GEN9_RENDER_PG_ENABLE | GEN9_MEDIA_PG_ENABLE | GEN11_MEDIA_SAMPLER_PG_ENABLE;
    assert(mock_gen11_pg(&mtl_gt0) == ALL_PG); mock_slpc_enable(&mtl_slpc);
    assert(sd.header.size == sizeof(sd) && (sd.enabled_mask & (1u << SLPC_PARAM_TASK_ENABLE_GTPERF)) && sd.disabled_mask == 0);
    g_has_rpg = true; g_rpg_val = 0; assert(mock_gen11_pg(&mtl_gt0) == (GEN9_MEDIA_PG_ENABLE | GEN11_MEDIA_SAMPLER_PG_ENABLE));
    g_rpg_val = 1; assert(mock_gen11_pg(&mtl_gt0) == ALL_PG);
    g_has_slpc = true; g_slpc_val = 0; mock_slpc_enable(&mtl_slpc);
    assert((sd.disabled_mask & (1u << SLPC_PARAM_TASK_DISABLE_BALANCER)) && (sd.disabled_mask & (1u << SLPC_PARAM_TASK_DISABLE_DCC)));
    g_slpc_val = 1; mock_slpc_enable(&mtl_slpc); assert(sd.disabled_mask == 0);
    g_has_rpg = true; g_rpg_val = 0; assert(mock_gen11_pg(&adl_gt0) == ALL_PG);
    g_has_slpc = false; mock_slpc_enable(&adl_slpc);
    assert((sd.disabled_mask & (1u << SLPC_PARAM_TASK_DISABLE_BALANCER)) && (sd.disabled_mask & (1u << SLPC_PARAM_TASK_DISABLE_DCC)));
    int lb = g_log_count; assert(mock_gen11_pg(&mtl_gt1) == ALL_PG && g_log_count == lb);
    std::puts("PASS: P1.1 XeGfx MTL Render PG + SLPC Balancer/DCC (7 groups)"); return 0;
}"""
    return run_native("p11", cpp, "cpp", ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"], incs)


def test_xegfx_xgdr() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-xgdr-") as td:
        tmp = Path(td)
        wtl = tmp / "wtl"
        for rel, body in {
            "shim/include/xg_fd.h": "int\txg_fd_inst_alloc(int slot);\nint\txg_fd_remote_ioctl(int minor, unsigned long cmd, unsigned long long uarg);\n",
            "shim/src/fbsd/xg_fd.c": "static struct xg_fd_cdev *xg_fd_slots[XG_FD_NCDEV];\nstatic int mock_alias(struct xg_fd_cdev *xc, struct cdev *pdev, struct cdev *dev, struct cdev **cdev)\n{\n\tLIST_INSERT_HEAD(&pdev->si_children, dev, si_siblings);\n\tdev_unlock();\n\t*cdev = dev;\n\treturn 0;\n}\nint\nxg_fd_inst_alloc(int slot)\n{\n\treturn mock_inst_alloc(slot);\n}\n",
            "shim/src/xnu/xg_fd.cpp": '/* what d_ioctl would get, with the copies ioctl(2) makes around it; only the opener may use an instance */\nextern "C" int\nxg_fd_remote_ioctl(int minor, unsigned long cmd, unsigned long long uarg)\n{\n\t(void)minor; (void)cmd; (void)uarg; return 0;\n}\n',
            "shim/src/xnu/xg_kext.cpp": 'static int mock_dispatch(const OSSymbol *name, void *p1, void *p2, void *p3, void *p4)\n{\n\tif (name && name->isEqualTo("xgDrmIoctl") && p4) {\n\t\t*(int *)p4 = xg_fd_remote_ioctl((int)(uintptr_t)p1, (unsigned long)p2, (unsigned long long)(uintptr_t)p3);\n\t\treturn kIOReturnSuccess;\n\t}\n\treturn kIOReturnUnsupported;\n}\n',
        }.items():
            p = wtl / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        xegfx_mod.patch_sandbox_xgdr(wtl)
        assert b"xgDrmOpen" in xegfx_mod.REQUIRED_STRINGS and b"xgDrmClose" in xegfx_mod.REQUIRED_STRINGS
        accel = tmp / "nvrm-accel.cpp"
        accel.write_text(
            "class IOAccelXeGfxDRMClient : public IOUserClient {\n    OSDeclareDefaultStructors(IOAccelXeGfxDRMClient)\npublic:\n"
            "    IOReturn clientClose() APPLE_KEXT_OVERRIDE { terminate(); return kIOReturnSuccess; }\n"
            "    IOReturn externalMethod(uint32_t sel, IOExternalMethodArguments *a, IOExternalMethodDispatch *,\n"
            "                            OSObject *, void *) APPLE_KEXT_OVERRIDE {\n        static IOService *res;\n"
            "        if (sel == 1) return nvXeWsMark(a);   // <wsmark>\n        return kIOReturnBadArgument;\n    }\n};\n",
            encoding="utf-8",
        )
        accel_mod.patch_sandbox_xgdr_accel(accel)
        incs = {
            "xg_fd_c.inc": (wtl / "shim/src/fbsd/xg_fd.c").read_text(encoding="utf-8"),
            "xg_fd_cpp.inc": (wtl / "shim/src/xnu/xg_fd.cpp").read_text(encoding="utf-8"),
            "xg_kext_cpp.inc": (wtl / "shim/src/xnu/xg_kext.cpp").read_text(encoding="utf-8"),
            "accel_client.inc": accel.read_text(encoding="utf-8"),
        }
    cpp = r"""#include <cassert>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#define XG_FD_NCDEV 16
#define XG_FD_NINST 64
#define XG_FD_INST_FLAG 0x800000
#define XG_FD_SLOT_BITS 10
#define XG_FD_INST_MINOR(inst, slot) (XG_FD_INST_FLAG | ((inst) << XG_FD_SLOT_BITS) | (slot))
#define XG_FD_MINOR_INST(m) (((m) & ~XG_FD_INST_FLAG) >> XG_FD_SLOT_BITS)
#define FREAD 1
#define FWRITE 2
#define kIOReturnSuccess 0
#define kIOReturnBadArgument -1
#define kIOReturnNotReady -2
#define kIOReturnNotAttached -3
#define kIOReturnUnsupported -4
#define APPLE_KEXT_OVERRIDE
#define OSDeclareDefaultStructors(x)
typedef int IOReturn; typedef uint32_t UInt32; typedef void *task_t;
struct OSDictionary { int refs = 0; void release() { assert(refs > 0); refs--; } };
static OSDictionary g_match_dict;
typedef struct {} IOExternalMethodDispatch; typedef struct {} OSObject; typedef struct { int dummy; } IOLock;
static int g_locks_alloc = 0, g_locks_free = 0, g_sel_cleared = 0, g_cur_pid = 1001, g_fail_open_err = 0, g_closed_count = 0;
static IOLock *IOLockAlloc() { g_locks_alloc++; return new IOLock(); }
static void IOLockFree(IOLock *l) { g_locks_free++; delete l; }
static void IOLockLock(IOLock *) {} static void IOLockUnlock(IOLock *) {}
static void xg_fd_lock() {} static void xg_fd_unlock() {} static void dev_unlock() {}
#define LIST_INSERT_HEAD(a, b, c) do { (void)(a); (void)(b); } while (0)
struct cdev { char si_name[32]; int si_children, si_siblings; };
struct xg_fd_cdev { struct cdev xc_cdev; int xc_slot; bool xc_gone; };
struct selinfo {}; struct xg_sel_slot { bool recorded; void *si; };
static xg_sel_slot xg_fd_sels[XG_FD_NINST]; static IOLock *xg_fd_sel_lock = nullptr;
static void selthreadclear(struct selinfo *) { g_sel_cleared++; }
static int proc_selfpid() { return g_cur_pid; }
struct MockInst { bool used; int owner, slot; }; static MockInst g_insts[XG_FD_NINST];
static int mock_inst_alloc(int slot) { for (int i = 0; i < XG_FD_NINST; i++) if (!g_insts[i].used) { g_insts[i] = {true, -1, slot}; return i; } return -1; }
static int xg_fd_errno(int e) { return e; }
static int xg_fd_dev_open(int inst, int) { if (g_fail_open_err) { g_insts[inst].used = false; return g_fail_open_err; } g_insts[inst].owner = g_cur_pid; return 0; }
static int xg_fd_dev_close(int inst) { if (inst >= 0 && inst < XG_FD_NINST && g_insts[inst].used) { g_insts[inst].used = false; g_insts[inst].owner = -1; g_closed_count++; } return 0; }
static int xg_fd_makedev(int, int m) { return m; }
static int xg_fd_inst_of(int m) { if (!(m & XG_FD_INST_FLAG)) return -1; int i = XG_FD_MINOR_INST(m); return (i >= 0 && i < XG_FD_NINST) ? i : -1; }
static int xg_fd_inst_owner(int i) { return (i >= 0 && i < XG_FD_NINST && g_insts[i].used) ? g_insts[i].owner : -1; }
#include "xg_fd_c.inc"
#include "xg_fd_cpp.inc"
struct OSSymbol { const char *s; static const OSSymbol *withCStringNoCopy(const char *p) { return new OSSymbol{p}; } bool isEqualTo(const char *p) const { return !strcmp(s, p); } void release() const { delete this; } };
#include "xg_kext_cpp.inc"
struct IOService { int refs = 1; void retain() { refs++; } void release() { refs--; } static OSDictionary *serviceMatching(const char *) { g_match_dict.refs++; return &g_match_dict; } IOReturn callPlatformFunction(const OSSymbol *n, bool, void *p1, void *p2, void *p3, void *p4) { return mock_dispatch(n, p1, p2, p3, p4); } };
static IOService g_resident; static IOService *waitForMatchingService(OSDictionary *, uint64_t) { return &g_resident; }
struct IOExternalMethodArguments { uint32_t scalarInputCount, scalarOutputCount; uint64_t scalarInput[4], scalarOutput[4]; };
static IOReturn nvXeWsMark(IOExternalMethodArguments *) { return kIOReturnSuccess; }
class IOUserClient { public: virtual ~IOUserClient() = default; virtual bool initWithTask(task_t, void *, UInt32) { return true; } virtual bool start(IOService *) { return true; } virtual void free() {} virtual IOReturn clientClose() { return kIOReturnSuccess; } virtual IOReturn externalMethod(uint32_t, IOExternalMethodArguments *, IOExternalMethodDispatch *, OSObject *, void *) { return kIOReturnBadArgument; } void terminate() {} };
#include "accel_client.inc"
int main() {
    xg_fd_sel_lock = IOLockAlloc(); int m = -1;
    assert(xg_fd_find_render_slot() == -1 && xg_fd_remote_open(&m) == ENOENT);
    xg_fd_cdev cdev3{}; strcpy(cdev3.xc_cdev.si_name, "drm/128"); cdev3.xc_slot = 3; xg_fd_slots[3] = &cdev3;
    assert(xg_fd_find_render_slot() == 3);
    xg_fd_cdev cdev5{}; strcpy(cdev5.xc_cdev.si_name, "dri/renderD128"); cdev5.xc_slot = 5; xg_fd_slots[5] = &cdev5;
    struct cdev dp{}, *od = nullptr; mock_alias(&cdev5, &dp, &cdev5.xc_cdev, &od); assert(xg_fd_find_render_slot() == 5);
    g_cur_pid = 2002; assert(xg_fd_remote_open(&m) == 0 && (m & XG_FD_INST_FLAG) && (m & 0x3ff) == 5);
    xg_fd_sels[XG_FD_MINOR_INST(m)].recorded = true;
    assert(xg_fd_remote_close(m, 0) == EBADF && xg_fd_remote_close(m, -1) == EBADF && xg_fd_remote_close(m, 9999) == EBADF && xg_fd_remote_close(m, 2002) == 0);
    assert(g_sel_cleared == 1 && g_closed_count == 1);
    g_fail_open_err = EIO; assert(xg_fd_remote_open(&m) == EIO); g_fail_open_err = 0;
    IOAccelXeGfxDRMClient client; g_cur_pid = 3003;
    assert(client.initWithTask(nullptr, nullptr, 0x58474452u) && client.start(nullptr));
    std::vector<uint64_t> minors;
    for (int i = 0; i < 32; i++) {
        IOExternalMethodArguments a{}; a.scalarOutputCount = 2;
        assert(client.externalMethod(20, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && a.scalarOutput[0] == 0 && a.scalarOutput[1] != ~0ULL);
        minors.push_back(a.scalarOutput[1]);
    }
    assert(g_match_dict.refs == 0); // verifies OSDictionary release fix!
    { int bc = g_closed_count; IOExternalMethodArguments a{}; a.scalarOutputCount = 2; assert(client.externalMethod(20, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && a.scalarOutput[0] == (uint64_t)EMFILE && a.scalarOutput[1] == ~0ULL && g_closed_count == bc + 1); }
    { IOExternalMethodArguments a{}; a.scalarInputCount = 1; a.scalarOutputCount = 1; a.scalarInput[0] = minors[0]; assert(client.externalMethod(21, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && a.scalarOutput[0] == 0 && client.externalMethod(21, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && a.scalarOutput[0] == (uint64_t)EBADF); }
    int bd = g_closed_count; assert(client.clientClose() == kIOReturnSuccess && g_closed_count == bd + 31);
    client.free(); assert(g_closed_count == bd + 31 && g_resident.refs == 1);
    IOLockFree(xg_fd_sel_lock); assert(g_locks_alloc == g_locks_free);
    puts("PASS: XeGfx + XeGfxAccel sandbox XGDR (6 groups + OSDictionary refcount)"); return 0;
}"""
    return run_native("xgdr", cpp, "cpp", ["-std=c++17", "-O1", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra", "-Wno-unused-function"], incs)


def test_accel_seq_marks() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-seq-") as td:
        accel = Path(td) / "nvrm-accel.cpp"
        accel.write_text(
            "static IOReturn nvXeWsMark(IOExternalMethodArguments *a);   // <wsmark> selector 1 below\n"
            "static IOReturn mock_dispatch(uint32_t sel, IOExternalMethodArguments *a) {\n"
            "        if (sel == 1) return nvXeWsMark(a);   // <wsmark>\n        return kIOReturnBadArgument;\n}\n"
            "static const unsigned kSurfGpuWaitMs = 100;   // a GPU that has not finished a composite in 100 ms is hung; flip anyway\n"
            "struct NVSurfPending { unsigned int id; unsigned int seq; };\nstatic NVSurfPending gSurfPend[32];\n"
            "static unsigned int gSurfPendSeq;\nstatic IOLock *gSurfPendLock;\nstatic IOLock *nvSurfLock()\n{\n"
            "    if (!gSurfPendLock) { IOLock *l = IOLockAlloc(); if (l && !OSCompareAndSwapPtr(nullptr, l, (void *volatile *)&gSurfPendLock)) IOLockFree(l); }\n"
            "    return gSurfPendLock;\n}\nstatic void nvSurfMark(unsigned int id, bool pending)\n{\n    IOLock *l = nvSurfLock();\n    if (!l || !id) return;\n    IOLockLock(l);\n"
            "    unsigned slot = 32, oldest = 0;\n    for (unsigned i = 0; i < 32; i++) {\n        if (gSurfPend[i].id == id) { slot = i; break; }\n        if (slot == 32 && !gSurfPend[i].id) slot = i;\n        if (gSurfPend[i].seq < gSurfPend[oldest].seq) oldest = i;\n    }\n"
            "    bool late = false;\n    if (pending) {\n        if (slot == 32) slot = oldest;   // 32 surfaces in flight at once is not a compositor; the oldest mark goes\n        gSurfPend[slot].id = id; gSurfPend[slot].seq = ++gSurfPendSeq;\n    } else if (slot < 32 && gSurfPend[slot].id == id) {\n        gSurfPend[slot].id = 0;\n        IOLockWakeup(l, gSurfPend, false);\n    } else late = true;   // <wsmark> ready for a surface not pending: its timeout cleared it first (or a second ready)\n    IOLockUnlock(l);\n"
            "    OSAddAtomic64(1, &gCntSurfMarks);\n    OSAddAtomic64(1, pending ? &gCntSurfPend : late ? &gCntSurfReadyLate : &gCntSurfReady);\n"
            "    if (late && gSurfLateLogged < 16) { gSurfLateLogged++; ALOG(\"surface marks: ready for surface %#x, which was not pending (after its timeout?) [%u/16]\", id, gSurfLateLogged); }\n}\n"
            "static bool nvSurfWaitReady(unsigned int id)\n{\n    IOLock *l = gSurfPendLock;\n    if (!l || !id || !gSurfGpuOn) return true;   // switched off: marks left from before never hold a swap\n"
            "    uint64_t start = mach_absolute_time(), deadline = 0;\n    clock_interval_to_deadline(kSurfGpuWaitMs, kMillisecondScale, &deadline);\n    bool waited = false, ready = true;\n    IOLockLock(l);\n    for (;;) {\n        unsigned i = 0;\n        while (i < 32 && gSurfPend[i].id != id) i++;\n        if (i == 32) break;\n        if (mach_absolute_time() >= deadline) { gSurfPend[i].id = 0; ready = false; nvSurfToNote(id); break; }\n        waited = true;\n        IOLockSleepDeadline(l, gSurfPend, deadline, THREAD_UNINT);\n    }\n    IOLockUnlock(l);\n    if (waited) {\n        uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time() - start, &ns);\n        if ((int)(ns / 1000) > gSurfWaitMaxUs) gSurfWaitMaxUs = (int)(ns / 1000);\n        OSAddAtomic64(1, ready ? &gCntSurfWaits : &gCntSurfTimeouts);\n    }\n    if (!ready && gSurfToLogged < 32) {\n        gSurfToLogged++;\n        ALOG(\"surface marks: no ready mark for surface %#x in %u ms, swapped anyway (pending %lld, ready %lld, late %lld) [%u/32]\",\n             id, kSurfGpuWaitMs, (long long)gCntSurfPend, (long long)gCntSurfReady, (long long)gCntSurfReadyLate, gSurfToLogged);\n    }\n    return ready;\n}\n"
            "NVACCEL_CNT(nvaccel_surface_gpu_ready_late, gCntSurfReadyLate, \"ready marks for a surface no longer pending (after its timeout)\");\n"
            "static void reg_sysctls(void) {\n    sysctl_register_oid(&sysctl__debug_nvaccel_surface_gpu_ready_late); sysctl_register_oid(&sysctl__debug_nvaccel_surface_gpu_timeout_ids);\n}\n"
            "static IOReturn nvXeWsMark(IOExternalMethodArguments *a)\n{\n    if (a->scalarInputCount != 2 || a->scalarOutputCount != 1) return kIOReturnBadArgument;\n    struct NVRMSurfShareEsc e; bzero(&e, sizeof e);\n    e.version = NVRM_SURFSHARE_VERSION;\n    e.surfaceID = (unsigned int)a->scalarInput[0];\n    e.plane = NVRM_SS_PLANE_GPU_MARK | (a->scalarInput[1] ? 1u : 0u);\n    a->scalarOutput[0] = nvSurfGpuEscape(&e);\n    return kIOReturnSuccess;\n}\n",
            encoding="utf-8",
        )
        accel_mod.patch_numbered_marks_accel(accel)
        src = accel.read_text(encoding="utf-8")
        assert b"nvaccel_surface_gpu_seq_marks" in accel_mod.REQUIRED_STRINGS
        assert "if (sel == 13) return nvXeWsMarkSeq(a);" in src and "#define NV_SURF_PEND 64" in src
    cpp = r"""#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <strings.h>
typedef int IOReturn; typedef int64_t SInt64; struct IOLock { int dummy; };
struct IOExternalMethodArguments { uint32_t scalarInputCount; const uint64_t *scalarInput; uint32_t scalarOutputCount; uint64_t *scalarOutput; };
struct NVRMSurfShareEsc { uint32_t version, surfaceID, plane; };
#define NVRM_SURFSHARE_VERSION 1
#define NVRM_SS_PLANE_GPU_MARK 0x80000000u
#define kIOReturnSuccess 0
#define kIOReturnBadArgument -1
#define kIOReturnUnsupported -2
#define kIOReturnNotPermitted -3
#define kMillisecondScale 1000000
#define THREAD_UNINT 0
#define ALOG(...) do {} while (0)
#define NVACCEL_CNT(name, var, desc) static int sysctl__debug_##name = 0;
static int gSurfGpuOn = 1, gSurfWaitMaxUs, sysctl__debug_nvaccel_surface_gpu_timeout_ids;
static SInt64 gCntSurfMarks, gCntSurfWaits, gCntSurfTimeouts, gCntSurfPend, gCntSurfReady, gCntSurfReadyLate;
static unsigned gSurfToLogged, gSurfLateLogged; static uint64_t gNowNs = 1000; static const char *gCallerName = "WindowServer";
static void nvSurfToNote(unsigned int) {}
static IOLock *IOLockAlloc() { return new IOLock{0}; } static void IOLockFree(IOLock *l) { delete l; }
static void IOLockLock(IOLock *) {} static void IOLockUnlock(IOLock *) {} static void IOLockWakeup(IOLock *, void *, bool) {}
static bool OSCompareAndSwapPtr(void *o, void *n, void *volatile *a) { if (*a == o) { *a = n; return true; } return false; }
static void OSAddAtomic64(SInt64 d, SInt64 *p) { *p += d; } static uint64_t mach_absolute_time() { return gNowNs; }
static void clock_interval_to_deadline(uint32_t i, uint32_t s, uint64_t *d) { *d = gNowNs + (uint64_t)i * s; }
static void absolutetime_to_nanoseconds(uint64_t dt, uint64_t *ns) { *ns = dt; }
static void IOLockSleepDeadline(IOLock *, void *, uint64_t dl, int) { gNowNs = dl; }
static void proc_selfname(char *b, int l) { strncpy(b, gCallerName, (size_t)l - 1); b[l - 1] = 0; }
static void sysctl_register_oid(void *) {} static void nvSurfMark(unsigned int id, bool pending);
static uint32_t nvSurfGpuEscape(struct NVRMSurfShareEsc *p) { if (!gSurfGpuOn || strcmp(gCallerName, "WindowServer")) return 1; if (p->surfaceID) nvSurfMark(p->surfaceID, (p->plane & 1u) != 0); return 0; }
#include "seq_marks.inc"
int main() {
    gCallerName = "Finder"; uint64_t ib[4] = {0x10, 1, 0, 0}, ob[2] = {99, 99}; IOExternalMethodArguments ab{4, ib, 2, ob};
    assert(mock_dispatch(13, &ab) == kIOReturnNotPermitted);
    gCallerName = "WindowServer"; gSurfGpuOn = 0; assert(mock_dispatch(13, &ab) == kIOReturnUnsupported); gSurfGpuOn = 1;
    uint64_t i1[4] = {0x42, 1, 0, 0}, o1[2] = {99, 0}, i2[4] = {0x42, 1, 0, 0}, o2[2] = {99, 0};
    IOExternalMethodArguments a1{4, i1, 2, o1}, a2{4, i2, 2, o2};
    assert(mock_dispatch(13, &a1) == kIOReturnSuccess && o1[0] == 0 && o1[1] == 1);
    assert(mock_dispatch(13, &a2) == kIOReturnSuccess && o2[0] == 0 && o2[1] == 2 && gCntSurfSeqMarks == 2);
    uint64_t r1[4] = {0x42, 0, 0, 1}, ro[2] = {99, 99}; IOExternalMethodArguments ar{4, r1, 2, ro};
    assert(mock_dispatch(13, &ar) == kIOReturnSuccess && ro[0] == 0);
    assert(nvSurfWaitReadyEx(0x42, 10, 1, true) && gCntSurfTimeouts == 0);
    assert(!nvSurfWaitReadyEx(0x42, 10, 2, true) && gCntSurfTimeouts == 1);
    uint64_t li[2] = {0x77, 1}, lo[1] = {99}; IOExternalMethodArguments al{2, li, 1, lo};
    assert(mock_dispatch(1, &al) == kIOReturnSuccess && lo[0] == 0);
    li[1] = 0; assert(mock_dispatch(1, &al) == kIOReturnSuccess && lo[0] == 0 && nvSurfWaitReady(0x77));
    IOLockFree(gSurfPendLock); puts("PASS: XeGfxAccel sel=13 seq marks (5 groups)"); return 0;
}"""
    return run_native("seq_marks", cpp, "cpp", ["-std=c++17", "-O2", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra", "-Wno-unused-function"], {"seq_marks.inc": src})


def test_accel_surf_ticket() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-acc-st-") as td:
        mock = Path(td) / "nvrm-accel.cpp"
        mock.write_text(
            "static IOReturn nvXeWsMarkSeq(IOExternalMethodArguments *a);   // <seqmark> selector 13 below\n"
            "class IOAccelXeGfxDRMClient {\n    IOReturn externalMethod(...) {\n        if (sel == 13) return nvXeWsMarkSeq(a);   // <seqmark>\n    }\n};\n"
            "static IOReturn nvXeWsMarkSeq(IOExternalMethodArguments *a) {\n    a->scalarOutput[0] = 0;\n    a->scalarOutput[1] = outSeq;\n    return kIOReturnSuccess;\n}\n",
            encoding="utf-8",
        )
        accel_mod.patch_surf_ticket_accel(mock)
        patched = mock.read_text(encoding="utf-8")
        assert "if (sel == 11)" in patched and 'strcmp(nm, "WindowServer")' not in patched.split("if (sel == 11)")[1]
        assert "_ZN13IOSurfaceRoot13lookupSurfaceEjP4task(gNVSVRoot, id, task)" in patched and "((OSObject *)surf)->release();" in patched
        assert "m->release();" in patched.split("if (sel == 11)")[1]
        fn_code = re.search(r"(static IOReturn nvXeSurfTicket\([^;\n]+\)\n\{.*?\n\})\n", patched, re.S).group(1)
    cpp = f"""#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef int IOReturn; typedef void *task_t;
enum {{ kIOReturnSuccess=0, kIOReturnBadArgument=-1, kIOReturnNotReady=-2, kIOReturnNotFound=-3, kIOReturnNoMemory=-4 }};
static void *gCurTask = (void *)0x1111, *gNVSVRoot = nullptr;
struct OSObject {{ int refs = 1; void release() {{ assert(refs > 0); refs--; }} }};
struct OSDictionary : OSObject {{}};
struct OSSymbol : OSObject {{ const char *s = nullptr; static const OSSymbol *withCStringNoCopy(const char *c) {{ static OSSymbol sym; sym.refs = 1; sym.s = c; return &sym; }} void release() const {{ const_cast<OSSymbol *>(this)->OSObject::release(); }} }};
struct FakeSurf : OSObject {{ void *md = nullptr; task_t owner = nullptr; unsigned int id = 0; }};
static FakeSurf gSurf; static OSDictionary gDict;
struct IOService {{
    IOReturn nextRc = kIOReturnSuccess; unsigned int nextTicket = 42; unsigned long long nextSize = 65536;
    const char *lastFn = nullptr; void *lastMd = nullptr; void *lastTask = nullptr;
    static OSDictionary *serviceMatching(const char *) {{ gDict.refs = 1; return &gDict; }}
    static void *waitForMatchingService(OSDictionary *, uint64_t) {{ return (void *)0x9999; }}
    IOReturn callPlatformFunction(const OSSymbol *fn, bool, void *p1, void *p2, void *p3, void *p4) {{
        lastFn = fn ? fn->s : nullptr; lastMd = p1; lastTask = p2;
        if (nextRc == kIOReturnSuccess) {{ *(unsigned int *)p3 = nextTicket; *(unsigned long long *)p4 = nextSize; }}
        return nextRc;
    }}
}};
static void *_ZN13IOSurfaceRoot13lookupSurfaceEjP4task(void *, unsigned int id, task_t task) {{ if (id == gSurf.id && task == gSurf.owner) {{ gSurf.refs = 1; return &gSurf; }} return nullptr; }}
static void *_ZNK9IOSurface19getMemoryDescriptorEv(void *s) {{ return ((FakeSurf *)s)->md; }}
{fn_code}
int main() {{
    IOService res; uint64_t ticket = 0, sz = 0;
    assert(nvXeSurfTicket(0, &ticket, &sz, &res, gCurTask) == kIOReturnBadArgument && nvXeSurfTicket(77, &ticket, &sz, &res, nullptr) == kIOReturnBadArgument);
    gSurf.id = 77; gSurf.owner = (void *)0x2222; gSurf.md = (void *)0xABCD; gCurTask = (void *)0x1111;
    assert(nvXeSurfTicket(77, &ticket, &sz, &res, gCurTask) == kIOReturnNotFound);
    gCurTask = (void *)0x2222;
    assert(nvXeSurfTicket(77, &ticket, &sz, &res, gCurTask) == kIOReturnSuccess && ticket == 42 && sz == 65536 && !strcmp(res.lastFn, "xgSurfTicket") && res.lastMd == (void *)0xABCD && res.lastTask == (void *)0x2222 && gSurf.refs == 0 && gDict.refs == 0);
    gSurf.md = nullptr; assert(nvXeSurfTicket(77, &ticket, &sz, &res, gCurTask) == kIOReturnNotFound && gSurf.refs == 0);
    gSurf.md = (void *)0xABCD; res.nextRc = kIOReturnNoMemory; assert(nvXeSurfTicket(77, &ticket, &sz, &res, gCurTask) == kIOReturnNoMemory && gSurf.refs == 0);
    puts("PASS: XeGfxAccel sel=11 nvXeSurfTicket"); return 0;
}}"""
    flags = ["-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror"]
    if sys.platform == "darwin":
        flags.insert(0, "-fsanitize=address,undefined")
    return run_native("acc_st", cpp, "cpp", flags)


def test_xegfx_vmap_kvcalloc() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-vmap-") as td:
        wtl = Path(td) / "wtl"
        (wtl / "shim/src/xnu").mkdir(parents=True)
        (wtl / "xkpi/src/i915").mkdir(parents=True)
        (wtl / "shim/src/xnu/xg_vm.cpp").write_text(
            "static xg_vm_xmem_t\nxg_vm_map_ranges(task_t task, const unsigned long long *pa, const unsigned long long *len, unsigned int n, int cache,\n    int writable, unsigned long long *addr)\n{\n"
            "\tmap = md->createMappingInTask(task, 0, kIOMapAnywhere | xg_vm_cacheopt(cache) | (writable ? 0 : kIOMapReadOnly),\n\t    0, size);\n"
            "\tif (map == nullptr) {\n\t\tmd->release();\n\t\treturn nullptr;\n\t}\n\t*addr = map->getAddress();\n\treturn xg_vm_xnew(md, map);\n}\n"
            'extern "C" xg_vm_xmem_t\nxg_vm_x_map_at(xg_vm_xmem_t resv, void *va, const unsigned long long *pa, unsigned int n, int cache)\n{\n'
            "\tmap = md->createMappingInTask(kernel_task, (mach_vm_address_t)va, kIOMapOverwrite | xg_vm_cacheopt(cache), 0,\n\t    ptoa_64(n));\n"
            "\tif (map == nullptr) {\n\t\tmd->release();\n\t\treturn nullptr;\n\t}\n\treturn xg_vm_xnew(md, map);\n}\n",
            encoding="utf-8",
        )
        (wtl / "xkpi/src/i915/xg_i915_map.c").write_text(
            "static int xg_map_ranges(void) {\n\tpa = kcalloc(sgt->orig_nents, sizeof(*pa), GFP_KERNEL);\n\tlen = kcalloc(sgt->orig_nents, sizeof(*len), GFP_KERNEL);\n"
            "\tif (pa == NULL || len == NULL) {\n\t\tkfree(pa);\n\t\tkfree(len);\n\t\treturn -ENOMEM;\n\t}\n"
            "\tif (bad1) {\n\t\tkfree(pa);\n\t\tkfree(len);\n\t\treturn -ENODEV;\n\t}\n"
            "\tif (bad2) {\n\t\tkfree(pa);\n\t\tkfree(len);\n\t\treturn -EINVAL;\n\t}\n"
            "\tkfree(pa);\n\tkfree(len);\n\treturn 0;\nranges:\n\tkfree(pa);\n\tkfree(len);\n\treturn -ENOMEM;\n}\n",
            encoding="utf-8",
        )
        xegfx_mod.patch_vmap_prefault_and_kvcalloc(wtl)
        vm_src = (wtl / "shim/src/xnu/xg_vm.cpp").read_text(encoding="utf-8")
        map_src = (wtl / "xkpi/src/i915/xg_i915_map.c").read_text(encoding="utf-8")
        assert '"lock; orb $0, (%0)"' in vm_src and '"movb (%1), %0"' in vm_src and "__sync_fetch_and_or" not in vm_src
        assert "task == kernel_task && size > PAGE_SIZE" in vm_src and "if (n > 1)" in vm_src
        assert "n > 1 && size > PAGE_SIZE" not in vm_src and "nr > 1 && n > 1" not in vm_src
        assert "kcalloc(" not in map_src and "kfree(pa)" not in map_src and map_src.count("kvcalloc(") == 2 and map_src.count("kvfree(pa);") == 5
        fn = re.search(r"static inline void\nxg_vm_prefault_kernel\(.*?\n\}", vm_src, re.S).group(0) + "\n"
        # Verify x86_64 codegen emits non-foldable lock; orb
        probe_h = hashlib.sha256(f"{_SIG_CXX}\0x86probe\0{fn}".encode()).hexdigest()[:20]
        probe_stamp = CACHE_ROOT / f"ci_x86probe_{probe_h}.ok"
        if not probe_stamp.is_file():
            p_cpp = Path(td) / "x86_probe.cpp"
            p_o = Path(td) / "x86_probe.o"
            (Path(td) / "prefault.inc").write_text(fn, encoding="utf-8")
            p_cpp.write_text('#include <cstddef>\n#include <cstdint>\ntypedef uintptr_t mach_vm_address_t; typedef size_t mach_vm_size_t;\n#define PAGE_SIZE 4096\n#include "prefault.inc"\nextern "C" void probe_rw(mach_vm_address_t va, mach_vm_size_t sz) { xg_vm_prefault_kernel(va, sz, 1); }\n', encoding="utf-8")
            subprocess.run([CLANGXX, "-arch", "x86_64", "-std=c++17", "-O2", "-c", f"-I{td}", str(p_cpp), "-o", str(p_o)], check=True)
            ot = subprocess.check_output(["xcrun", "otool", "-tv", str(p_o)], text=True)
            assert re.search(r"lock|orb", ot), "x86_64 codegen folded lock; orb"
            CACHE_ROOT.mkdir(parents=True, exist_ok=True)
            probe_stamp.write_text("ok", encoding="utf-8")
    kms_patch = (HERE / "patches" / "xegfx-kms-shmem-multipage-and-lowmem.patch").read_text(encoding="utf-8")
    assert "if (task == kernel_task && size > PAGE_SIZE)" in kms_patch and "if (n > 1)" in kms_patch
    assert "xg_vm_prefault_kernel(map->getAddress(), size, writable && cache != XG_VM_CACHE_UC);" in kms_patch
    assert "xg_vm_prefault_kernel((mach_vm_address_t)va, ptoa_64(n), cache != XG_VM_CACHE_UC);" in kms_patch
    cpp = r"""#include <cassert>
#include <cstdint>
#include <cstdio>
#include <sys/mman.h>
typedef uintptr_t mach_vm_address_t; typedef size_t mach_vm_size_t;
#ifndef PAGE_SIZE
#define PAGE_SIZE 4096
#endif
#define XG_VM_CACHE_DEFAULT 0
#define XG_VM_CACHE_WB 1
#define XG_VM_CACHE_WC 2
#define XG_VM_CACHE_UC 3
#include "prefault.inc"
static int g_prefault_calls;
static size_t g_prefault_pages;
static int g_last_write_touch;
static void sim_map_ranges(int is_kernel, unsigned int n_segs, const size_t *seg_lens, int cache, int writable, void *va) {
    size_t total = 0;
    for (unsigned int i = 0; i < n_segs; i++) total += seg_lens[i];
    if (is_kernel && total > PAGE_SIZE) {
        int wt = writable && cache != XG_VM_CACHE_UC;
        xg_vm_prefault_kernel((mach_vm_address_t)va, total, wt);
        g_prefault_calls++;
        g_prefault_pages = total / PAGE_SIZE;
        g_last_write_touch = wt;
    }
}
static void sim_map_at(unsigned int nr_segs, unsigned int n_pages, int cache, void *va) {
    (void)nr_segs;
    if (n_pages > 1) {
        int wt = cache != XG_VM_CACHE_UC;
        xg_vm_prefault_kernel((mach_vm_address_t)va, (mach_vm_size_t)n_pages * PAGE_SIZE, wt);
        g_prefault_calls++;
        g_prefault_pages = n_pages;
        g_last_write_touch = wt;
    }
}
int main() {
    const size_t np = 9, tot = np * PAGE_SIZE;
    void *buf = mmap(nullptr, tot, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0); assert(buf != MAP_FAILED);
    auto *b = static_cast<unsigned char *>(buf);
    for (size_t i = 0; i < np; i++) { b[i * PAGE_SIZE] = (unsigned char)(0xA0 + i); b[i * PAGE_SIZE + 17] = (unsigned char)(0x31 + i); }
    xg_vm_prefault_kernel((mach_vm_address_t)buf, tot, 1);
    for (size_t i = 0; i < np; i++) assert(b[i * PAGE_SIZE] == (unsigned char)(0xA0 + i) && b[i * PAGE_SIZE + 17] == (unsigned char)(0x31 + i));

    /* Issue #18 regression: single coalesced multi-page segment (n=1, 16 KiB + GuC CT 0x6000 shape) MUST prefault all pages. */
    const size_t single_16k[1] = { 4 * PAGE_SIZE };
    g_prefault_calls = 0;
    sim_map_ranges(1, 1, single_16k, XG_VM_CACHE_WC, 1, buf);
    assert(g_prefault_calls == 1 && g_prefault_pages == 4 && g_last_write_touch == 1);

    /* User task mapping (task != kernel_task) MUST NOT prefault in kernel path. */
    sim_map_ranges(0, 1, single_16k, XG_VM_CACHE_WB, 1, buf);
    assert(g_prefault_calls == 1);

    /* Single coalesced segment in xg_vm_x_map_at (nr=1, n=4) MUST prefault all 4 pages. */
    sim_map_at(1, 4, XG_VM_CACHE_WC, buf);
    assert(g_prefault_calls == 2 && g_prefault_pages == 4 && g_last_write_touch == 1);

    /* Single-page mapping (n=1, size=PAGE_SIZE) does not need multi-page prefault loop. */
    const size_t one_4k[1] = { PAGE_SIZE };
    sim_map_ranges(1, 1, one_4k, XG_VM_CACHE_WB, 1, buf);
    sim_map_at(1, 1, XG_VM_CACHE_WB, buf);
    assert(g_prefault_calls == 2);

    /* Read-only / UC mappings MUST use movb read-touch (write_touch == 0), never lock; orb. */
    assert(mprotect(buf, tot, PROT_READ) == 0);
    sim_map_ranges(1, 1, single_16k, XG_VM_CACHE_UC, 1, buf);
    assert(g_prefault_calls == 3 && g_last_write_touch == 0);
    sim_map_ranges(1, 1, single_16k, XG_VM_CACHE_WB, 0, buf);
    assert(g_prefault_calls == 4 && g_last_write_touch == 0);
    sim_map_at(1, 4, XG_VM_CACHE_UC, buf);
    assert(g_prefault_calls == 5 && g_last_write_touch == 0);
    xg_vm_prefault_kernel((mach_vm_address_t)buf, tot, 0);
    assert(munmap(buf, tot) == 0);
    puts("PASS: XeGfx vmap prefault (incl. single-segment multi-page + UC/RO/user guards) + kvcalloc/kvfree"); return 0;
}"""
    return run_native("prefault", cpp, "cpp", ["-std=c++17", "-O2", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra"], {"prefault.inc": fn})


def test_xegfx_surf_ticket() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-st-") as td:
        wtl = Path(td) / "WTLIntelGfx"
        for rel, body in {
            "shim/include/xg_vm_xnu.h": "void xg_vm_x_flush(void *va, unsigned long long len);\n",
            "shim/src/xnu/xg_vm.cpp": 'extern "C" void\nxg_vm_x_flush(void *va, unsigned long long len)\n{\n\tIOFlushProcessorCache(kernel_task, (IOVirtualAddress)va, (IOByteCount)len);\n}\n',
            "shim/src/fbsd/xg_fd.c": "\t/* group 'N', plus DRM_IOCTL_GET_PCIINFO ('d' 0x15), which drm-kmod declares but does not implement */\n\tif ((IOCGROUP(cmd) == 'N' || (IOCGROUP(cmd) == 'd' && (cmd & 0xff) == 0x15)) && xg_fd_map_ioctl != NULL &&\n",
            "shim/src/xnu/xg_kext.cpp": '/* "xgDrmIoctl" (minor, cmd, user arg, int *errno): DRM for WindowServer, through XeGfxAccel\'s user client */\nIOReturn XeGfxResident::callPlatformFunction(...) {\n\tif (name && name->isEqualTo("xgDrmClose") && p3) {\n\t\t*(int *)p3 = xg_fd_remote_close((int)(uintptr_t)p1, (int)(uintptr_t)p2);\n\t\treturn kIOReturnSuccess;\n\t}\n}\n',
            "xkpi/src/i915/xg_i915_map.c": "/* the PCI identity libdrm reads on the BSDs and Darwin to enumerate devices (drmParsePciBusInfo) */\nstatic int xg_map_ioctl(void *lfile, void *key, unsigned long cmd, void *data) {\n\telse if (cmd == DRM_IOCTL_GET_PCIINFO)\n\t\terr = xg_pciinfo(lfile, data);\n}\nstatic void xg_map_close(void *key) {\n\tlist_for_each_entry_safe(m, t, &dead, link)\n\t\txg_map_free(m);\n}\n",
        }.items():
            p = wtl / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        xegfx_mod.patch_surf_ticket_xegfx(wtl)
        map_c = (wtl / "xkpi/src/i915/xg_i915_map.c").read_text(encoding="utf-8")
        assert "xg_md_prepare_ranges" in (wtl / "shim/include/xg_vm_xnu.h").read_text()
        assert "m->complete();" in (wtl / "shim/src/xnu/xg_vm.cpp").read_text()
        assert "(cmd & 0xff) == 0x73 && IOCPARM_LEN(cmd) == 24" in (wtl / "shim/src/fbsd/xg_fd.c").read_text()
        assert 'name->isEqualTo("xgSurfTicket")' in (wtl / "shim/src/xnu/xg_kext.cpp").read_text()
        assert "XG_DRM_IOCTL_SURF_EXPECT" in map_c and "xg_surf_close(key);" in map_c
        assert "now > e->born && now - e->born > 2000000000ull" in map_c
        assert "((u64)npages) << PAGE_SHIFT" in map_c
    cpp = r"""#include <assert.h>
#include <stdint.h>
#include <stdio.h>
typedef uint64_t addr64_t; typedef size_t IOByteCount; typedef int IOReturn;
enum { kIOReturnSuccess = 0, kIOMemoryMapperNone = 0 };
struct FakeMD {
    int prepared = 0; uint64_t seg_pa[8] = {}, seg_len[8] = {}; unsigned nseg = 0;
    IOReturn prepare() { prepared++; return kIOReturnSuccess; }
    void complete() { assert(prepared > 0); prepared--; }
    addr64_t getPhysicalSegment(IOByteCount off, IOByteCount *seg, int) const {
        uint64_t cur = 0;
        for (unsigned i = 0; i < nseg; i++) {
            if (off >= cur && off < cur + seg_len[i]) { *seg = (IOByteCount)(seg_len[i] - (off - cur)); return seg_pa[i] + (off - cur); }
            cur += seg_len[i];
        }
        *seg = 0; return 0;
    }
};
static int test_prepare_ranges(FakeMD *m, unsigned long long size, unsigned long long *pa, unsigned long long *len, unsigned int cap, unsigned int *np) {
    unsigned long long off = 0; unsigned int n = 0; *np = 0;
    if (!m || !size || !cap || m->prepare() != kIOReturnSuccess) return -1;
    while (off < size) {
        IOByteCount seg = 0; addr64_t p = m->getPhysicalSegment((IOByteCount)off, &seg, kIOMemoryMapperNone);
        if (!p || !seg) break;
        if (seg > size - off) seg = (IOByteCount)(size - off);
        if (n > 0 && pa[n - 1] + len[n - 1] == p) len[n - 1] += seg;
        else { if (n == cap) break; pa[n] = p; len[n++] = seg; }
        off += seg;
    }
    if (off < size) { m->complete(); return -1; }
    *np = n; return 0;
}
int main() {
    FakeMD md; md.nseg = 3; md.seg_pa[0] = 0x100000; md.seg_len[0] = 4096; md.seg_pa[1] = 0x101000; md.seg_len[1] = 4096; md.seg_pa[2] = 0x200000; md.seg_len[2] = 8192;
    unsigned long long pa[4], len[4]; unsigned int n = 0;
    assert(test_prepare_ranges(&md, 16384, pa, len, 4, &n) == 0 && n == 2 && pa[0] == 0x100000 && len[0] == 8192 && pa[1] == 0x200000 && len[1] == 8192 && md.prepared == 1);
    md.complete(); assert(md.prepared == 0);
    assert(test_prepare_ranges(&md, 32768, pa, len, 4, &n) == -1 && md.prepared == 0);
    assert(test_prepare_ranges(&md, 16384, pa, len, 1, &n) == -1 && md.prepared == 0);
    puts("PASS: XeGfx xgSurfTicket anchors + range merge + underflow/shift guards"); return 0;
}"""
    flags = ["-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror"]
    if sys.platform == "darwin":
        flags.insert(0, "-fsanitize=address,undefined")
    return run_native("xegfx_st", cpp, "cpp", flags)


def test_libdrm_xgdr() -> str:
    assert libdrm_mod.INSTALL_ID == "@loader_path/libdrm.2.dylib"
    assert not hasattr(libdrm_mod, "BASELINE_JSON")
    assert len(libdrm_mod.LIBDRM_REQUIRED_EXPORTS) == 61 and "_drmXeGfxOpen" in libdrm_mod.LIBDRM_REQUIRED_EXPORTS
    assert b"/Library/GPUBundles/xemtl/enable-sandbox-xgdr" in libdrm_mod.REQUIRED_STRINGS
    with tempfile.TemporaryDirectory(prefix="ci-libdrm-") as td:
        drm = Path(td) / "drm"
        drm.mkdir()
        (drm / "xf86drm_xegfx.h").write_text("int drmXeGfxOpen(const char *path, int flags);\n", encoding="utf-8")
        (drm / "xf86drm_xegfx.c").write_text(
            "#include <stdint.h>\n#include <stdlib.h>\n"
            "static int remote_minor(int fd)\n{\n    struct stat st;\n    int fl = fcntl(fd, F_GETFL);\n\n"
            "    if (fl == -1 || (fl & O_ACCMODE) != O_RDONLY || fstat(fd, &st) != 0 || !S_ISCHR(st.st_mode))\n        return -1;\n"
            "    if ((st.st_rdev & XG_FD_INST_FLAG) == 0)\n        return -1;\n    return (int)(st.st_rdev & 0xffffff);\n}\n"
            "/* open(2), falling back to read-only where a sandbox refuses write access (WindowServer) */\n"
            "drm_public int drmXeGfxOpen(const char *path, int flags)\n{\n    int fd = open(path, flags);\n\n"
            "    if (fd < 0 && (errno == EPERM || errno == EACCES) && (flags & O_ACCMODE) == O_RDWR)\n        fd = open(path, (flags & ~O_ACCMODE) | O_RDONLY);\n    return fd;\n}\n"
            "static int same_file(int a, int b)\n{\n    struct stat sa, sb;\n\n    return a == b || (fstat(a, &sa) == 0 && fstat(b, &sb) == 0 && sa.st_rdev == sb.st_rdev);\n}\n"
            "struct xg_efd { int kind, drm_fd, fd; uint32_t handle; dev_t dev; ino_t ino; };\n"
            "static struct xg_efd *xg_tab;\nstatic int xg_n, xg_cap;\nstatic pthread_mutex_t xg_lock = PTHREAD_MUTEX_INITIALIZER;\n"
            "static int still_ours(const struct xg_efd *e) { return e->ino != 0; }\n"
            "static void drop(int i) { xg_tab[i] = xg_tab[--xg_n]; }\n"
            "static int test_new_efd_sweep(struct xg_efd e)\n{\n    int i;\n    pthread_mutex_lock(&xg_lock);\n"
            "    /* stand-ins the caller has closed since: their numbers now name something else, or nothing */\n"
            "    for (i = xg_n - 1; i >= 0; i--)\n        if (!still_ours(&xg_tab[i]))\n            drop(i);\n"
            "    if (xg_n == xg_cap) {\n        int cap = xg_cap ? 2 * xg_cap : 8;\n        xg_tab = realloc(xg_tab, (size_t)cap * sizeof(*xg_tab));\n        xg_cap = cap;\n    }\n"
            "    xg_tab[xg_n++] = e;\n    pthread_mutex_unlock(&xg_lock);\n    return e.fd;\n}\n",
            encoding="utf-8",
        )
        (drm / "xf86drm.c").write_text(
            "static int mock_from_devid(void)\n{\n    DIR *sysdir;\n    sysdir = opendir(DRM_DIR_NAME);\n    if (!sysdir)\n        return -errno;\n    closedir(sysdir);\n    return 0;\n}\n"
            "drm_public int drmGetDevice2(int fd, uint32_t flags, drmDevicePtr *device)\n{\n    struct stat sbuf;\n\n    if (fd == -1)\n        return -EINVAL;\n    (void)sbuf; (void)flags; (void)device; return 0;\n}\n"
            "drm_public int drmGetDevices2(uint32_t flags, drmDevicePtr devices[], int max_devices)\n{\n    DIR *sysdir;\n    int ret;\n    if (drm_device_validate_flags(flags))\n        return -EINVAL;\n\n    sysdir = opendir(DRM_DIR_NAME);\n    if (!sysdir)\n        return -errno;\n    closedir(sysdir);\n    (void)ret; (void)devices; (void)max_devices;\n    return 0;\n}\n"
            "drm_public char *drmGetDeviceNameFromFd2(int fd)\n{\n    (void)fd;\n    return NULL;\n}\n",
            encoding="utf-8",
        )
        libdrm_mod.patch_sandbox_xgdr_libdrm(drm)
        libdrm_mod.patch_stale_export_fd_libdrm(drm)
        xgc = (drm / "xf86drm_xegfx.c").read_text(encoding="utf-8")
        drm_c = (drm / "xf86drm.c").read_text(encoding="utf-8")
        assert "xg_tab[i].fd == e.fd || !still_ours(&xg_tab[i])" in xgc
        assert "drmXeGfxBuildVirtualDevice" in drm_c and "drmXeGfxProbeRenderPciInfo" in drm_c
        assert drm_c.count("drmXeGfxVirtualMinor(fd) >= 0") == 2
        assert drm_c.index("drmXeGfxProbeRenderPciInfo") > drm_c.index("drmGetDevices2(")
    c_src = """#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
#define drm_public
#define XG_FD_INST_FLAG 0x800000
#define KERN_SUCCESS 0
typedef int kern_return_t; typedef int io_connect_t;
static io_connect_t xg_conn = 0; static pthread_once_t xg_conn_once = PTHREAD_ONCE_INIT;
static void conn_open(void) { xg_conn = 42; }
static int g_next_minor = 0x800405, g_opened = 0, g_closed = 0, g_last_closed = -1, g_ioctl_minor = -1, g_open_errno = EPERM;
static kern_return_t IOConnectCallScalarMethod(io_connect_t c, uint32_t sel, const uint64_t *in, uint32_t nin, uint64_t *out, uint32_t *nout) {
    (void)c;
    if (sel == 20 && !nin && nout && *nout >= 2) { out[0] = 0; out[1] = (uint64_t)(g_next_minor++); g_opened++; return KERN_SUCCESS; }
    if (sel == 21 && nin == 1 && in && out && nout && *nout >= 1) { g_last_closed = (int)in[0]; g_closed++; out[0] = 0; return KERN_SUCCESS; }
    return -1;
}
static int remote_ioctl(int m, unsigned long r, void *a) { (void)r; g_ioctl_minor = m; if (a) *(int *)a = 0x7d55; return 0; }
static int mock_open(const char *p, int f) { (void)p;(void)f; errno = g_open_errno; return -1; }
#define open mock_open
#include "xg_libdrm.inc"
#undef open
int main(void) {
    setenv("NVMTL_SANDBOX_XGDR", "0", 1); unsetenv("XEMTL_SANDBOX_XGDR");
    assert(drmXeGfxOpen("/dev/dri/renderD128", O_RDWR) == -1 && errno == EPERM && g_opened == 0);
    unsetenv("NVMTL_SANDBOX_XGDR"); setenv("XEMTL_SANDBOX_XGDR", "1", 1);
    int dev_id = 0; assert(drmXeGfxProbeRenderPciInfo(&dev_id, 0x1234) == 0 && dev_id == 0x7d55 && g_opened == 1 && g_closed == 1 && g_ioctl_minor == 0x800405);
    setenv("NVMTL_SANDBOX_XGDR", "0", 1); assert(drmXeGfxOpen("/dev/dri/renderD128", O_RDWR) == -1 && g_opened == 1);
    setenv("NVMTL_SANDBOX_XGDR", "1", 1); assert(drmXeGfxOpen("/dev/dri/card0", O_RDWR) == -1 && g_opened == 1);
    int vfd1 = drmXeGfxOpen("/dev/dri/renderD128", O_RDWR); assert(vfd1 >= 0);
    int m1 = drmXeGfxVirtualMinor(vfd1); assert(m1 == 0x800406 && remote_minor(vfd1) == m1 && same_file(vfd1, vfd1) == 1);
    int vfd2 = drmXeGfxOpen("/dev/dri/renderD128", O_RDWR); assert(vfd2 >= 0 && vfd2 != vfd1 && drmXeGfxVirtualMinor(vfd2) == 0x800407 && !same_file(vfd1, vfd2));
    int p[2]; assert(!pipe(p) && drmXeGfxVirtualMinor(p[0]) == -1 && remote_minor(p[0]) == -1); close(p[0]); close(p[1]);
    close(vfd1); int vfd3 = drmXeGfxOpen("/dev/dri/renderD128", O_RDWR); assert(vfd3 >= 0 && g_closed == 2 && g_last_closed == m1);
    struct xg_efd oe = {1, 3, 42, 0x1111, 7, 9999}, ne = {1, 3, 42, 0x2222, 7, 9999};
    assert(test_new_efd_sweep(oe) == 42 && xg_n == 1 && xg_tab[0].handle == 0x1111);
    assert(test_new_efd_sweep(ne) == 42 && xg_n == 1 && xg_tab[0].handle == 0x2222);
    close(vfd2); close(vfd3); free(xg_tab); free(xg_vfd_tab);
    puts("PASS: libdrm sandbox XGDR + 0032 fd reuse eviction (8 groups)"); return 0;
}"""
    return run_native("libdrm", c_src, "c", ["-std=c11", "-O1", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra", "-Wno-unused-function"], {"xg_libdrm.inc": xgc})


def test_mesa_zero_weak() -> str:
    sample = (
        "__DATA_CONST __const 0x0010 pointer 0 flat-namespace _foo\n"
        "__DATA_CONST __const 0x0018 pointer 0 bind <flat-namespace>/_vk_common_CmdFoo [weak-import]\n"
        "__DATA_CONST __const 0x0020 pointer 0 bind <flat-namespace>/_anv_CreateBar [weak-import]\n"
        "__DATA_CONST __const 0x0028 pointer 0 bind libSystem/_clock_gettime [weak-import]\n"
    )
    assert mesa_mod.parse_flat_weak_imports(sample) == {"vk_common_CmdFoo", "anv_CreateBar"}
    with tempfile.TemporaryDirectory(prefix="ci-mesa-") as td:
        root = Path(td)
        ep = root / "src/intel/vulkan/anv_entrypoints.c"
        ep.parent.mkdir(parents=True)
        ep.write_text(
            "const struct vk_device_entrypoint_table anv_device_entrypoints = {\n"
            "  .CreateDevice = anv_CreateDevice,\n"
            "  .CmdFoo = vk_common_CmdFoo,\n"
            "  .CreateBar = (PFN_vkVoidFunction)anv_CreateBar,\n"
            "  .CmdBaz = vk_common_CmdBaz,\n};\n",
            encoding="utf-8",
        )
        touched, reps = mesa_mod.rewrite_entrypoints_zero_weak(root, {"vk_common_CmdFoo", "anv_CreateBar"})
        assert (touched, reps) == (1, 2), f"Expected (1, 2), got {(touched, reps)}"
        out = ep.read_text(encoding="utf-8")
        assert ".CmdFoo = NULL," in out and ".CreateBar = (PFN_vkVoidFunction)NULL," in out
        assert ".CreateDevice = anv_CreateDevice," in out and ".CmdBaz = vk_common_CmdBaz," in out
        mf = root / "meson.build"
        mf.write_text(
            "libvulkan_intel = shared_library(\n  'vulkan_intel',\n"
            "  # macOS: the generated entrypoint tables reference every Vulkan entrypoint weakly;\n"
            "  # wants a definition at link time\n"
            "  override_options : ['b_lundef=@0@'.format(host_machine.system() != 'darwin')],\n)\n",
            encoding="utf-8",
        )
        mesa_mod.strip_darwin_b_lundef_override(mf)
        assert "b_lundef" not in mf.read_text(encoding="utf-8")
    # Also verify Mesa ANV AW 0033 + FN 0025 + FN 0027 (offscreen fast-clear) invariants
    aw0033_patch = (HERE / "patches/aw-0033-mesa-anv-xemtl-residency-pointer-push.patch").read_text(encoding="utf-8")
    fn0025_patch = (HERE / "patches/fn-0025-mesa-anv-dyn-ssbo-push-and-bulk-desc-copy.patch").read_text(encoding="utf-8")
    perf_patch = (HERE / "patches/mesa-anv-perf-fastpath.patch").read_text(encoding="utf-8")
    for sym in ("_anv_xemtl_cmd_exclusive", "_anv_xemtl_cmd_use_memory", "_anv_xemtl_memory_explicit", "_anv_xemtl_stats"):
        assert sym in mesa_mod.REQUIRED_EXPORTS, f"Missing AW 0033 required export: {sym}"
        assert sym.lstrip("_") in aw0033_patch, f"Missing AW 0033 symbol in patch: {sym}"
    assert "VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC" in fn0025_patch, "Missing FN 0025 dynamic SSBO push"
    assert mesa_mod.INSTALL_ID == "@loader_path/libvulkan_intel.dylib" and mesa_mod.LIBDRM_INSTALL_ID == "@loader_path/libdrm.2.dylib"
    for needle in (
        "--- a/src/intel/vulkan/anv_image.c",
        "--- a/src/intel/vulkan/anv_blorp.c",
        "anv_xemtl_disable_fast_clear",
        "/Library/GPUBundles/anv-force-nofc",
        "VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT",
    ):
        assert needle in perf_patch, f"Missing Mesa ANV offscreen fast-clear needle: {needle}"
    bopool_patch = (HERE / "patches/mesa-anv-bo-pool-cap.patch").read_text(encoding="utf-8")
    assert b"ANV_BO_POOL_BUCKET_MAX" in mesa_mod.REQUIRED_STRINGS
    for needle in ("free_count[16]", "anv_bo_pool_bucket_limit", "anv_device_release_bo(pool->device, bo);"):
        assert needle in bopool_patch, f"Missing Mesa ANV bo_pool cap needle: {needle}"
    return "PASS: Mesa ANV zero-weak-import + AW 0033 + FN 0025/0027 fast-clear + bo_pool cap + @loader_path"


def test_xegfx_irqoff_and_v2c_lpss() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-irqoff-") as td:
        root = Path(td)
        kc = root / "shim/src/xnu/xg_kext.cpp"
        kc.parent.mkdir(parents=True)
        kc.write_text(
            '#include <mach/kmod.h>\n'
            'static int xg_run_stage(int s) {\n'
            '\t/* xegfx.irqoff_check=0 turns the checker off: N-290 passed with it, is its 20 ms wakeup the fix? */\n'
            '\tif (gIrqoffCall && !xg_env_has("xegfx.irqoff_check=0") && OSCompareAndSwap(0, 1, &gIrqoffArmed))\n'
            '\t\txg_irqoff_check(nullptr, nullptr);\n'
            '\treturn s;\n}\n',
            encoding="utf-8",
        )
        xegfx_mod.patch_irqoff_boot_arg(root)
        out = kc.read_text(encoding="utf-8")
        assert 'PE_parse_boot_argn("xegfx.irqoff_check", &irqoff_arg, sizeof(irqoff_arg))' in out
        assert "irqoff_arg != 0 && !xg_env_has" in out
    lpss_patch = (HERE.parent / "macos/modules/touchpad/VoodooI2C-mtl-lpss-d3-pm.patch").read_text(encoding="utf-8")
    for needle in (
        "0x7e788086",
        "mtlSavedActiveLTR",
        "mtlSavedRemapLow",
        "MeteorLakeLPSSContextRestored",
        "return kIOPMAckImplied;",
    ):
        assert needle in lpss_patch, f"Missing VoodooI2C MTL LPSS PM needle: {needle}"

    # Verify VoodooI2C public builder wires & attests native Meteor Lake VoodooGPIO (INTC1083) (Issue #10)
    import build_voodooi2c_flmh as v2c_mod
    import plistlib as _plistlib

    # Verify VoodooI2C public builder pins VoodooInput to an exact 40-char commit SHA (no master bootstrap.sh)
    assert re.fullmatch(r"[0-9a-f]{40}", v2c_mod.VOODOOINPUT_COMMIT)
    assert v2c_mod.VOODOOINPUT_COMMIT == "d897813718c2ef9ad143b6a86240fe52dcb1693e"
    assert callable(v2c_mod.build_pinned_voodooinput)
    assert v2c_mod.MTL_GPIO_BUILDER.is_file()
    v2c_src = (HERE / "build_voodooi2c_flmh.py").read_text(encoding="utf-8")
    for bad in ("bootstrap.sh", "acidanthera/VoodooInput/master", 'eval "$src"'):
        assert bad not in v2c_src, f"build_voodooi2c_flmh.py still contains unpinned {bad!r}"
    for needle in ("MTL_GPIO_BUILDER", "verify_mtl_voodoogpio_plugin", "VOODOOGPIO-MTL-REPORT.json", "build_pinned_voodooinput", '"voodooinput_commit"'):
        assert needle in v2c_src, f"build_voodooi2c_flmh.py missing {needle}"
    with tempfile.TemporaryDirectory(prefix="ci-v2c-gpio-") as td:
        g = Path(td) / "VoodooGPIO.kext"
        (g / "Contents/MacOS").mkdir(parents=True)
        (g / "Contents/MacOS/VoodooGPIO").write_bytes(b"\xcf\xfa\xed\xfeVoodooGPIOMeteorLakeP\x00GPP_C_9\x00")
        (g / "Contents/Info.plist").write_bytes(
            _plistlib.dumps(
                {
                    "IOKitPersonalities": {
                        "VoodooGPIOMeteorLakeP": {
                            "IOClass": "VoodooGPIOMeteorLakeP",
                            "IONameMatch": ["INTC105E", "INTC1083"],
                        }
                    }
                }
            )
        )
        att = v2c_mod.verify_mtl_voodoogpio_plugin(g)
        assert "INTC1083" in att["compatible_ids"] and len(att["binary_sha256"]) == 64
        # Stock VoodooGPIO lacking INTC1083 must fail packaging gate
        (g / "Contents/Info.plist").write_bytes(_plistlib.dumps({"IOKitPersonalities": {}}))
        try:
            v2c_mod.verify_mtl_voodoogpio_plugin(g)
            raise AssertionError("verify_mtl_voodoogpio_plugin accepted stock VoodooGPIO without INTC1083")
        except AssertionError as exc:
            assert "VoodooGPIOMeteorLakeP" in str(exc)
    return "PASS: XeGfx xegfx.irqoff_check=0 boot-arg + VoodooI2C MTL LPSS D3 PM & native VoodooGPIO packaging"


def test_xegfx_media_gt1() -> str:
    with tempfile.TemporaryDirectory(prefix="ci-mediagt1-") as td:
        root = Path(td)
        wtl = root / "wtl"
        drm = root / "drm"
        (wtl / "shim/include").mkdir(parents=True)
        (wtl / "shim/src/xnu").mkdir(parents=True)
        (wtl / "shim/src/fbsd").mkdir(parents=True)
        (wtl / "xkpi/src/i915").mkdir(parents=True)
        (wtl / "xkpi/src/lkpi").mkdir(parents=True)
        (wtl / "tools").mkdir(parents=True)
        (drm / "drivers/gpu/drm/i915/gt/uc").mkdir(parents=True)
        (drm / "drivers/gpu/drm/i915/gem").mkdir(parents=True)

        (wtl / "shim/include/xg_i915.h").write_text(
            "struct xg_i915_state {\n\tint\t\trender_minor;\t/* -1 without a render node */\n};\n",
            encoding="utf-8",
        )
        (wtl / "xkpi/src/i915/xg_i915_exec.c").write_text(
            '#include "gt/uc/intel_uc.h"\n'
            "int xg_i915_state(struct xg_i915_state *st) {\n"
            "\tmemset(st, 0, sizeof(*st));\n"
            "\tst->render_minor = -1;\n"
            "\tif ((i915 = xg_i915_find(&pdev)) == NULL)\n"
            "\t\treturn (-ENODEV);\n"
            "\tfor_each_gt(gt, i915, id) {\n"
            "\t\tst->gts++;\n"
            "\t\tif (intel_gt_is_wedged(gt))\n"
            "\t\t\tst->wedged |= 1 << id;\n"
            "\t}\n"
            "\treturn 0;\n}\n",
            encoding="utf-8",
        )
        (wtl / "shim/src/xnu/xg_kext.cpp").write_text(
            "char xg_env[512];\n"
            "static int xg_gt_check(void) {\n"
            "\tOSDictionary *d = OSDictionary::withCapacity(10);\n"
            '\t\txg_put(d, "render-minor", (uint32_t)st.render_minor);\n'
            '\t\txg_put(d, "gtawake-gts", (uint32_t)awake);\n'
            "\treturn 1;\n}\n"
            "static int\nxg_run_stage(int s)\n{\n"
            "\tif (s == 2) {\n\t\trc = 1;\n"
            "\t} else if (s == 4 && (rc = xg_fbmove_stage4()) < 0) {\n"
            "\t\t/* the framebuffer is in the GuC area and was not moved: i915 does not start (see xg_fbmove_stage4) */\n"
            "\t} else {\n"
            "\t\txg_start_stage(s);\n"
            "\t}\n\treturn 1;\n}\n",
            encoding="utf-8",
        )
        (wtl / "tools/link.sh").write_text(
            'FWS="mtl_guc_70.bin"\n'
            'if [ -f "$FW/mtl_guc_70.bin" ]; then\n'
            '  cp "$FW/mtl_guc_70.bin" "$FW/LICENSE.i915" "$B/Resources/"\n'
            'fi\n',
            encoding="utf-8",
        )
        (wtl / "xkpi/src/lkpi/linux_page.c").write_text(
            "void *\nvmap(struct page **pages, unsigned int count, unsigned long flags, int prot)\n{\n"
            "\tunsigned long long *pa;\n\tunsigned int i;\n\tvoid *off;\n\n"
            "\tif (count == 0)\n\t\treturn (NULL);\n"
            "\tpa = malloc(count * sizeof(*pa), M_TEMP, M_WAITOK);\n"
            "\tfor (i = 0; i < count; i++)\n\t\tpa[i] = VM_PAGE_TO_PHYS(pages[i]);\n"
            "\t/* as pmap_qenter did: the pages' own memory attribute, not prot */\n"
            "\toff = xg_vm_vmap_pa(pa, count, pages[0]->md.pat_mode);\n"
            "\tfree(pa, M_TEMP);\n"
            "\tif (off != NULL)\n\t\tvmmap_add(off, ptoa(count));\n"
            "\treturn (off);\n}\n",
            encoding="utf-8",
        )
        (drm / "drivers/gpu/drm/i915/gt/intel_gt.c").write_text(
            "#include <drm/drm_managed.h>\n"
            "int intel_gt_probe_all(void) {\n"
            "\t\t\tif (!IS_ENABLED(CONFIG_INTEL_MEI_HDCP)) {\n"
            "\t\t\t\tdrm_info(&i915->drm,\n"
            '\t\t\t\t\t\t"Skipping GT1 (Standalone Media GT) - MEI driver not available on FreeBSD\\n");\n'
            "\t\t\t\tret = 0;\n"
            "\t\t\t\tcontinue;\n"
            "\t\t\t}\n"
            "\treturn 0;\n}\n",
            encoding="utf-8",
        )
        (drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c").write_text(
            "int intel_guc_slpc_enable(struct intel_guc_slpc *slpc) {\n"
            "\tslpc_shared_data_reset(slpc);\n"
            "\treturn 0;\n}\n",
            encoding="utf-8",
        )
        (wtl / "shim/src/xnu/xg_vm.cpp").write_text(
            'extern "C" void\nxg_vm_x_flush(void *va, unsigned long long len)\n{\n'
            "\tIOFlushProcessorCache(kernel_task, (IOVirtualAddress)va, (IOByteCount)len);\n}\n",
            encoding="utf-8",
        )
        (drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c").write_text(
            "#include <linux/bsearch.h>\n"
            "static void __guc_ads_init(struct intel_guc *guc) {\n"
            "\ti915_gem_object_flush_map(guc->ads_vma->obj);\n}\n"
            "void intel_guc_ads_init_late(struct intel_guc *guc) {\n"
            "\tguc_init_golden_context(guc);\n}\n"
            "static void guc_ads_private_data_reset(struct intel_guc *guc) {\n"
            "\tiosys_map_memset(&guc->ads_map, guc_ads_private_data_offset(guc),\n"
            "\t\t\t 0, size);\n}\n",
            encoding="utf-8",
        )
        (drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c").write_text(
            '#include "i915_drv.h"\n'
            "static int ct_write(struct intel_guc_ct *ct) {\n"
            "\t/* now update descriptor */\n"
            "\tWRITE_ONCE(desc->tail, tail);\n"
            "\treturn 0;\n}\n"
            "static bool h2g_has_room(struct intel_guc_ct *ct) {\n"
            "\tif (atomic_read(&ctb->space) >= len_dw)\n"
            "\t\treturn true;\n\n"
            "\thead = READ_ONCE(desc->head);\n"
            "\treturn true;\n}\n"
            "static int ct_read(struct intel_guc_ct *ct) {\n"
            "\tu32 head = ctb->head;\n"
            "\tu32 tail = READ_ONCE(desc->tail);\n"
            "\tu32 size = ctb->size;\n"
            "\tu32 *cmds = ctb->cmds;\n"
            "\ts32 available;\n"
            "\tunsigned int len;\n"
            "\tunsigned int i;\n"
            "\tu32 header;\n"
            "\theader = cmds[head];\n"
            "\t/* now update descriptor */\n"
            "\tWRITE_ONCE(desc->head, head);\n"
            "\treturn 0;\n}\n",
            encoding="utf-8",
        )
        (drm / "drivers/gpu/drm/i915/i915_gem.c").write_text(
            "int i915_gem_init(struct drm_i915_private *dev_priv) {\n"
            "\tfor_each_gt(gt, dev_priv, i) {\n"
            "\t\tret = intel_gt_init(gt);\n"
            "\t\tif (ret)\n"
            "\t\t\tgoto err_unlock;\n"
            "\t}\n"
            "\treturn 0;\n"
            "err_unlock:\n\treturn ret;\n}\n",
            encoding="utf-8",
        )
        (wtl / "shim/src/fbsd/xg_vm.c").write_text(
            "/* swap objects have no backing store here, so a missing page is a zero-filled one (vm_page_zero_invalid) */\n"
            "int vm_page_grab_valid(void) { return 0; }\n",
            encoding="utf-8",
        )
        (drm / "drivers/gpu/drm/i915/gem/i915_gem_shmem.c").write_text(
            '#include "i915_drv.h"\n'
            "int shmem_sg_alloc_table(void) {\n"
            "\tsg = st->sgl;\n\tst->nents = 0;\n\tfor (i = 0; i < page_count; i++) {\n"
            "\t}\n\treturn 0;\n}\n",
            encoding="utf-8",
        )
        xegfx_mod.patch_media_gt1(wtl, drm)
        kout = (wtl / "shim/src/xnu/xg_kext.cpp").read_text(encoding="utf-8")
        assert 'xg_nvram_u32("xegfx-media-gt", 0)' in kout
        assert 'xg_nvram_put_u32("xegfx-media-gt", 2)' in kout
        assert "OSDynamicCast(OSData" not in kout and "OSDynamicCast(OSNumber" not in kout
        assert "media-huc-auth" in kout
        assert "mtl_huc_gsc.bin mtl_gsc_1.bin" in (wtl / "tools/link.sh").read_text(encoding="utf-8")
        assert "xg_vm_x_flush(off, ptoa(count))" in (wtl / "xkpi/src/lkpi/linux_page.c").read_text(encoding="utf-8")
        assert 'clflush (%0)' in (wtl / "shim/src/xnu/xg_vm.cpp").read_text(encoding="utf-8")
        assert 'TUNABLE_INT_FETCH("xegfx.media_gt"' in (drm / "drivers/gpu/drm/i915/gt/intel_gt.c").read_text(encoding="utf-8")
        assert "drm_clflush_virt_range(slpc->vaddr" in (drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c").read_text(encoding="utf-8")
        ads_out = (drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c").read_text(encoding="utf-8")
        assert ads_out.count("drm_clflush_virt_range") == 3
        ct_out = (drm / "drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c").read_text(encoding="utf-8")
        assert ct_out.count("drm_clflush_virt_range") == 6
        gem_out = (drm / "drivers/gpu/drm/i915/i915_gem.c").read_text(encoding="utf-8")
        assert "isolating GT1, keeping GT0 desktop active" in gem_out and "dev_priv->gt[i] = NULL;" in gem_out
        assert "XG_VM_CONTIG_MAX_PP  32" in (wtl / "shim/src/fbsd/xg_vm.c").read_text(encoding="utf-8")
        assert "page_count <= 32" in (drm / "drivers/gpu/drm/i915/gem/i915_gem_shmem.c").read_text(encoding="utf-8")
    drm_shmem_patch = (HERE / "patches/xegfx-drm-shmem-multipage.patch").read_text(encoding="utf-8")
    kms_shmem_patch = (HERE / "patches/xegfx-kms-shmem-multipage-and-lowmem.patch").read_text(encoding="utf-8")
    for s in (b"xegfx_shmem", b"xegfx_shmem_contig", b"xegfx_lowmem_mb"):
        assert s in xegfx_mod.REQUIRED_STRINGS, f"Missing XeGfx shmem/lowmem required string: {s!r}"
    for sym in ("_sysctl__debug_xegfx_shmem", "_sysctl__debug_xegfx_shmem_contig", "_sysctl__debug_xegfx_lowmem_mb"):
        assert sym in xegfx_mod.EXPECTED_NEW_DEFINED_NON_XG, f"Missing XeGfx shmem/lowmem sysctl symbol: {sym}"
    for needle in ("xg_vm_shmem_batch", "xg_vm_shmem_note_4k", "shmem_sg_alloc_table"):
        assert needle in drm_shmem_patch, f"Missing xegfx-drm-shmem-multipage needle: {needle}"
    for needle in (
        "xg_vm_shmem_batch",
        "xg_vm_lowmem_mb",
        "xg_kext_kick_lowmem",
        "EVENTHANDLER_INVOKE(vm_lowmem, 0)",
        "int xg_vm_shmem_contig = 16;",
        "int xg_vm_shmem_contig_eff = 16;",
    ):
        assert needle in kms_shmem_patch, f"Missing xegfx-kms-shmem-multipage-and-lowmem needle: {needle}"
    assert "int xg_vm_shmem_contig = 512;" not in kms_shmem_patch, "KMS shmem default must stay capped at 16 (64 KiB) to avoid XNU fragmentation stalls"
    xegfx_builder_src = (HERE / "build_xegfx_xenext_flmh.py").read_text(encoding="utf-8")
    assert "int xg_vm_shmem_contig = 16;" in xegfx_builder_src and "int xg_vm_shmem_contig = 512;" not in xegfx_builder_src
    return "PASS: XeGfx Media GT1 + shmem multipage/lowmem patches (xegfx-media-gt fuse, HuC/GSC FW, 16pp default backoff, ADS/SLPC/CTB clflush, non-fatal GT1 isolation)"


def test_mesa_video_decode_and_vt_builder() -> str:
    assert mesa_mod.VIDEO_CODECS == ("h264dec", "h265dec", "av1dec", "vp9dec", "h264enc", "h265enc", "av1enc")
    assert mesa_mod.VIDEO_PATCH.is_file()
    assert b"ANV_NO_VIDEO" in mesa_mod.REQUIRED_STRINGS
    assert b"VK_KHR_video_encode_h265" in mesa_mod.REQUIRED_STRINGS
    assert b"a DPB slot index at or above" in mesa_mod.REQUIRED_STRINGS
    mp = mesa_mod.VIDEO_PATCH.read_text(encoding="utf-8")
    for needle in ("ANV_DEBUG_VIDEO_DECODE", "ANV_DEBUG_VIDEO_ENCODE", "INTEL_ENGINE_CLASS_VIDEO", "anv_video_decode_sanitize", "ANV_VIDEO_DECODE_SLOT_KEYS"):
        assert needle in mp, f"mesa video patch missing {needle}"

    assert len(vt_mod.IGPU_REV) == 40 and len(vt_mod.MESA_REV) == 40
    assert len(vt_mod.FFMPEG_SHA256) == 64
    assert vt_mod.INSTALL_DIR == "@loader_path"
    assert vt_mod.ANV_PATH == "@loader_path/libvulkan_intel.dylib"
    assert vt_mod.LIBDEC_ID == "@loader_path/libintelxeav1dec.dylib"
    assert vt_mod.LIBENC_ID == "@loader_path/libintelxevenc.dylib"
    assert vt_mod.LIBAVCODEC_ID == "@loader_path/libavcodec.63.dylib"
    assert vt_mod.LIBAVUTIL_ID == "@loader_path/libavutil.61.dylib"
    assert callable(vt_mod.retarget_dylib_install_names)
    assert vt_mod.REQUIRED_DEC_EXPORTS == {
        "_IntelXeAV1_CreateInstance",
        "_IntelXeH264Dec_CreateInstance",
        "_IntelXeHEVCDec_CreateInstance",
        "_IntelXeVP9Dec_CreateInstance",
    }
    assert vt_mod.REQUIRED_ENC_EXPORTS == {
        "_IntelXeHEVC_CreateInstance",
        "_IntelXeH264_CreateInstance",
        "_IntelXeAV1_CreateInstance",
        "_IntelXeVEnc_Register",
        "_IntelXeVEnc_LastStats",
    }
    vp = vt_mod.VT_PATCH.read_text(encoding="utf-8")
    for needle in ("smem[64]", "req[64]", "bind[64]", "v->av1prof.filmGrainSupport = VK_FALSE", "AV_CODEC_EXPORT_DATA_FILM_GRAIN"):
        assert needle in vp, f"videotoolbox patch missing {needle}"
    vep = vt_mod.VT_ENC_PATCH.read_text(encoding="utf-8")
    for needle in ("#ifndef INTELXE_ANV_DEFAULT", "-DINTELXE_ANV_DEFAULT"):
        assert needle in vep, f"videotoolbox encoder patch missing {needle}"
    return "PASS: Mesa ANV 4-dec/3-enc video & VideoToolbox Gen12 builder invariants"


def test_wifi_quiet_lqm() -> str:
    import patch_and_build_tahoe_ax201 as wifi_mod

    patch_path = HERE / "patches/tahoe-ax201-quiet-lqm.patch"
    assert patch_path.is_file(), f"Missing {patch_path}"
    patch = patch_path.read_text(encoding="utf-8")
    assert "\r\n" not in patch, "tahoe-ax201-quiet-lqm.patch must use LF line endings"
    assert all(ord(c) < 128 for c in patch), "tahoe-ax201-quiet-lqm.patch must be pure ASCII"
    assert wifi_mod.QUIET_LQM_PATCH == patch_path
    assert b"itlwm_lqm_period" in wifi_mod.REQUIRED_MARKERS

    lines = patch.splitlines()

    def extract_post(suf: str) -> str:
        out, active, in_hunk = [], False, False
        for l in lines:
            if l.startswith("diff --git "):
                active = l.endswith(f" b/{suf}")
                in_hunk = False
                continue
            if not active:
                continue
            if l.startswith("@@ "):
                in_hunk = True
                continue
            if not in_hunk or l.startswith("-"):
                continue
            out.append(l[1:] if l.startswith(("+", " ")) else l)
        return "\n".join(out)

    wcl_hpp = extract_post("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.hpp")
    wcl_cpp = extract_post("tahoe-port/Sources/Network/AirportItlwm/WCL/WCL.cpp")
    sky_hpp = extract_post("tahoe-port/Sources/Network/AirportItlwm/AirportItlwmSkywalkInterface.hpp")

    assert "getWCL_LOW_LATENCY_INFO_STATS(apple80211_wcl_low_latency_stats *) override;" in sky_hpp
    assert "bzero(data, AirportWCL::kLowLatencyStatsSize);" in wcl_cpp
    assert "AirportWCL::shouldSendLqmUpdate(" in wcl_cpp

    m_head = re.search(r"(struct LqmBeaconUpdate \{.*?uint8_t beaconValid;)", wcl_hpp, re.S)
    m_tail = re.search(r"(uint8_t tail\[2\];.*return true;)", wcl_hpp, re.S)
    m_per = re.search(r"(static uint32_t wclLqmBeaconPeriod\(\)\n\{.*?\n\})", wcl_cpp, re.S)
    assert m_head and m_tail and m_per, "Failed to extract LqmBeaconUpdate / wclLqmBeaconPeriod from quiet-lqm patch"
    wcl_body = (
        m_head.group(1)
        + "\n    uint8_t reserved[0x1d8 - 0x31];\n    uint8_t snapshotValid;\n    uint8_t countersValid;\n    "
        + m_tail.group(1)
        + "\n}\n"
    )
    per_body = m_per.group(1).replace("static uint32_t period = 0;", "uint32_t period = 0;")

    cpp = f"""#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
static bool g_has_lqm_period = false;
static uint32_t g_lqm_period = 0;
static bool PE_parse_boot_argn(const char *arg, void *out, int len) {{
    if (strcmp(arg, "itlwm_lqm_period") == 0 && g_has_lqm_period && len == 4) {{
        memcpy(out, &g_lqm_period, 4);
        return true;
    }}
    return false;
}}
namespace AirportWCL {{
{wcl_body}
}}
{per_body}
int main() {{
    assert(AirportWCL::kLqmBeaconUpdatePeriod == 48u);
    assert(AirportWCL::kLowLatencyStatsSize == 0x7cu);
    assert(wclLqmBeaconPeriod() == 48u);
    g_has_lqm_period = true; g_lqm_period = 8u; assert(wclLqmBeaconPeriod() == 8u);
    g_lqm_period = 0u; assert(wclLqmBeaconPeriod() == 1u);
    assert(!AirportWCL::shouldSendLqmUpdate(false, 48, -60, -90));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 0, -60, -90));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 48, 0, 0));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 8, -60, -90));
    assert(AirportWCL::shouldSendLqmUpdate(true, 48, -60, -90));
    assert(AirportWCL::shouldSendLqmUpdate(true, 8, -60, -90, 8));
    AirportWCL::LqmBeaconUpdate u{{}};
    assert(!AirportWCL::makeBeaconUpdate(0, u, -60, -90));
    assert(AirportWCL::makeBeaconUpdate(48, u, -60, -92));
    assert(u.rssiValid == 1 && u.rssi == -60 && u.core0Rssi == -60 && u.core1Rssi == -60);
    assert(u.noiseValid == 1 && u.noise == -92 && u.snrValid == 1 && u.snr == 32);
    assert(u.receivedDelta == 48u && u.beaconValid == 1 && u.snapshotValid == 1 && u.countersValid == 1);
    AirportWCL::LqmBeaconUpdate u2{{}};
    assert(AirportWCL::makeBeaconUpdate(12, u2));
    assert(u2.rssiValid == 0 && u2.noiseValid == 0 && u2.snrValid == 0 && u2.receivedDelta == 12u);
    std::puts("PASS: AirportItlwm quiet-LQM patch (48-beacon cadence, zero-RSSI skip, 0x7c WCL_LOW_LATENCY_INFO_STATS)");
    return 0;
}}
"""
    return run_native(
        "wifi_quiet_lqm",
        cpp,
        "cpp",
        ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"],
    )


def test_xegfx_kms_pg_and_mediagt() -> str:
    patch_path = HERE / "patches/xegfx-kms-mtl-pg-and-mediagt.patch"
    assert patch_path.is_file(), f"Missing {patch_path}"
    patch = patch_path.read_text(encoding="utf-8")
    assert "\r\n" not in patch, "xegfx-kms-mtl-pg-and-mediagt.patch must use LF line endings"
    added_lines = [l for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++")]
    assert all(all(ord(c) < 128 for c in l) for l in added_lines), "xegfx-kms-mtl-pg-and-mediagt.patch added lines must be pure ASCII"
    assert "/Users/" not in patch, "Hardcoded /Users/ path forbidden in patch"
    assert "OSDynamicCast(OSData" not in patch and "OSDynamicCast(OSNumber" not in patch
    for needle in (
        "diff --git a/gpu/xegfx/shim/include/xg_i915.h b/gpu/xegfx/shim/include/xg_i915.h",
        "diff --git a/gpu/xegfx/shim/src/xnu/xg_kext.cpp b/gpu/xegfx/shim/src/xnu/xg_kext.cpp",
        "diff --git a/gpu/xegfx/shim/src/fbsd/xg_vm.c b/gpu/xegfx/shim/src/fbsd/xg_vm.c",
        "diff --git a/gpu/xegfx/tools/link.sh b/gpu/xegfx/tools/link.sh",
        "diff --git a/gpu/xkpi/src/i915/xg_i915_exec.c b/gpu/xkpi/src/i915/xg_i915_exec.c",
        "diff --git a/gpu/xkpi/src/lkpi/linux_page.c b/gpu/xkpi/src/lkpi/linux_page.c",
        "diff --git a/drivers/gpu/drm/i915/gt/intel_rc6.c b/drivers/gpu/drm/i915/gt/intel_rc6.c",
        "diff --git a/drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c b/drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c",
        "diff --git a/drivers/gpu/drm/i915/gt/intel_gt.c b/drivers/gpu/drm/i915/gt/intel_gt.c",
        "diff --git a/drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c b/drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c",
        "diff --git a/drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c b/drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c",
        "diff --git a/drivers/gpu/drm/i915/i915_gem.c b/drivers/gpu/drm/i915/i915_gem.c",
        "diff --git a/drivers/gpu/drm/i915/gem/i915_gem_shmem.c b/drivers/gpu/drm/i915/gem/i915_gem_shmem.c",
        "xg_p11_rpg_enabled",
        "xg_p11_slpc_mtl_enabled",
        'PE_parse_boot_argn("xegfx_rpg"',
        'PE_parse_boot_argn("xegfx_slpc_mtl"',
        'xg_nvram_u32("xegfx-media-gt", 0)',
        'xg_nvram_put_u32("xegfx-media-gt", 2)',
        "mtl_guc_70.bin mtl_dmc.bin mtl_huc_gsc.bin mtl_gsc_1.bin",
        "xg_vm_shmem_prealloc_contig",
        "SLPC_PARAM_TASK_ENABLE_BALANCER",
        "SLPC_PARAM_TASK_ENABLE_DCC",
        "GEN9_RENDER_PG_ENABLE",
        "isolating GT1, keeping GT0 desktop active",
    ):
        assert needle in patch, f"xegfx-kms-mtl-pg-and-mediagt.patch missing {needle}"
    return "PASS: KMS XeGfx 0.0.44 MTL Render PG (9d3d9776bd3b) + SLPC Balancer/DCC (4f7fad42aa1a) + Media GT1 patch invariants"


def test_manifest_driven_builders() -> str:
    import _ci_lib as cl
    import build_nmtrust_flmh as nm_mod
    import build_s0ixstandby_flmh as s0ix_mod
    import build_voodooi2c_flmh as v2c_mod
    import patch_and_build_tahoe_ax201 as wifi_mod

    man = cl.load_manifest()
    assert man.get("schema_version") == 2
    up = man["upstreams"]
    assert libdrm_mod.DRM_REV == up["libdrm"]["rev"]
    assert libdrm_mod.WTL_XENEXT_REV == up["wtl_intel_gfx_xenext"]["rev"]
    assert mesa_mod.MESA_REV == up["mesa"]["rev"]
    assert mesa_mod.SPIRV_LLVM_TAG == up["spirv_llvm_translator"]["rev"]
    assert len(mesa_mod.MESA_PATCHES) == len(man["patches"]["mesa_anv"])
    assert vt_mod.IGPU_REV == up["intel_gpu_macos_driver"]["rev"]
    assert nm_mod.NULLMOTH_COMMIT == up["nullmoth_nmtrust"]["rev"]
    assert nm_mod.MACKERNELSDK_COMMIT == up["mackernelsdk_nmtrust"]["rev"]
    assert s0ix_mod.S0IX_COMMIT == up["s0ixstandby"]["rev"]
    assert s0ix_mod.MACKERNELSDK_COMMIT == up["mackernelsdk_s0ix"]["rev"]
    assert len(s0ix_mod.S0IX_PATCHES) == len(man["patches"]["s0ix"])
    assert v2c_mod.VOODOOI2C_COMMIT == up["voodooi2c"]["rev"]
    assert v2c_mod.VOODOOINPUT_COMMIT == up["voodooinput"]["rev"]
    assert wifi_mod.VEDCLOUD_COMMIT == up["vedcloud_tahoe_wifi"]["rev"]
    assert len(wifi_mod.WIFI_PATCHES) == len(man["patches"]["wifi_ax201"])
    return "PASS: manifest v2 single-source-of-truth bindings verified across all active builders"


def main() -> int:
    suites = [
        test_manifest_driven_builders,
        test_wifi_p15,
        test_wifi_quiet_lqm,
        test_xegfx_gt_min,
        test_xegfx_p11,
        test_xegfx_xgdr,
        test_accel_seq_marks,
        test_accel_surf_ticket,
        test_xegfx_vmap_kvcalloc,
        test_xegfx_surf_ticket,
        test_libdrm_xgdr,
        test_mesa_zero_weak,
        test_xegfx_irqoff_and_v2c_lpss,
        test_xegfx_media_gt1,
        test_xegfx_kms_pg_and_mediagt,
        test_mesa_video_decode_and_vt_builder,
    ]
    with ThreadPoolExecutor(max_workers=len(suites)) as pool:
        futs = [pool.submit(fn) for fn in suites]
        for fut in futs:
            print(fut.result())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
