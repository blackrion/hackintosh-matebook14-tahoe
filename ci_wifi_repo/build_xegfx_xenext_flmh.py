#!/usr/bin/env python3
"""
Build official watchthelight-labs/WTLIntelGfx origin/xe-next (3800430) XeGfx.kext
for HUAWEI MateBook 14 2024 (FLMH-XX-PCB, Intel Arc Xe-LPG 8086:7D55) on macOS 26 Tahoe.

Includes official SLPC GT clock floor sysctls (0da7e39 + 3800430) + P3 boot-arg default:
  - debug.xegfx_gt_act (RO, live GT frequency in MHz)
  - debug.xegfx_gt_min (RW, GuC SLPC min frequency floor in MHz; 0 = driver default)
  - boot-arg xegfx_gt_min=<MHz> (optional; applied once after stage 4 SLPC bring-up; 0/absent = upstream default)
"""
from pathlib import Path
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import urllib.request

from _ci_lib import (
    codesign_bundle,
    find_sdk,
    git_shallow_clone,
    macho_uuid,
    nm_undef_symbols,
    run,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "build_xegfx_core"
WTL_DIR = WORK / "WTLIntelGfx"
XE_SRC = WORK / "xe-src"
DIST = ROOT / "dist"
BASELINE_JSON = ROOT / "baseline_xegfx_symbols.json"

WTL_XENEXT_REV = "380043070b2a34c25f336b416832d3f0f89ac61d"
DRM_KMOD_REV = "c16de0f9fa84f70b9551f69fde837a7f3a73c0e9"
FREEBSD_SRC_REV = "6c2e1cd39ed57f75bcc612515b70907b6f33170d"
GUC_FW_URL = "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/f2a23165093f/i915/mtl_guc_70.bin"
GUC_LIC_URL = "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/f2a23165093f/LICENSE.i915"
HUC_FW_URL = "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/f2a23165093f/i915/mtl_huc_gsc.bin"
HUC_FW_SIZE = 561152
HUC_FW_SHA256 = "3ea23f39e946122d1446565d1a07c0866bf3e3c8819b43134925371d877ca4cd"
GSC_FW_URL = "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/f2a23165093f/i915/mtl_gsc_1.bin"
GSC_FW_SIZE = 1142784
GSC_FW_SHA256 = "01e8e2bb0eae90e3b4471703bb04d1bd13adb43373480fb10be6f101b877e0f3"

REQUIRED_STRINGS = [
    b"xegfx_gt_min",
    b"xegfx_gt_act",
    b"boot-arg xegfx_gt_min=%d",
    b"xegfx.irqoff_check",
    b"xegfx-media-gt",
    b"xegfx_rpg",
    b"xegfx_slpc_mtl",
    b"xgDrmOpen",
    b"xgDrmClose",
    b"xgSurfTicket",
    b"xg_iosurface",
    b"mtl_guc_70.bin",
    b"mtl_huc_gsc.bin",
    b"mtl_gsc_1.bin",
    b"WindowServer",
    b"xegfx_shmem",
    b"xegfx_shmem_contig",
    b"xegfx_lowmem_mb",
]

EXPECTED_NEW_UNDEFINED = {
    "_proc_selfname",
}

EXPECTED_NEW_DEFINED_NON_XG = {
    "_sysctl__debug_xegfx_gt_min",
    "_sysctl__debug_xegfx_gt_act",
    "_sysctl__debug_xegfx_shmem",
    "_sysctl__debug_xegfx_shmem_contig",
    "_sysctl__debug_xegfx_lowmem_mb",
}


def patch_compositor_priority(wtl_dir: Path):
    """Allow WindowServer (_windowserver, UID 88) to raise its GuC context priority (ArrowWhatever 0028)."""
    fd_h = wtl_dir / "shim" / "include" / "xg_fd.h"
    txt = fd_h.read_text(encoding="utf-8")
    old = "int\txg_fd_xnu_issuser(void);\n"
    new = "int\txg_fd_xnu_issuser(void);\nint\txg_fd_xnu_is_compositor(void);\n"
    assert old in txt, f"Expected declaration not found in {fd_h}"
    fd_h.write_text(txt.replace(old, new, 1), encoding="utf-8")

    fd_c = wtl_dir / "shim" / "src" / "fbsd" / "xg_fd.c"
    txt = fd_c.read_text(encoding="utf-8")
    old = (
        "int\n"
        "priv_check(struct thread *td, int priv)\n"
        "{\n"
        "\t/* every privilege is the superuser's; XNU decides who that is */\n"
        "\treturn (xg_fd_xnu_issuser() ? 0 : EPERM);\n"
        "}\n"
    )
    new = (
        "int\n"
        "priv_check(struct thread *td, int priv)\n"
        "{\n"
        "\t/* allow WindowServer (_windowserver) to raise its GuC context priority (ArrowWhatever 0028) */\n"
        "\tif ((priv == PRIV_SCHED_SETPRIORITY || priv == PRIV_SCHED_RTPRIO) && xg_fd_xnu_is_compositor())\n"
        "\t\treturn (0);\n"
        "\t/* every privilege is the superuser's; XNU decides who that is */\n"
        "\treturn (xg_fd_xnu_issuser() ? 0 : EPERM);\n"
        "}\n"
    )
    assert old in txt, f"Expected priv_check not found in {fd_c}"
    fd_c.write_text(txt.replace(old, new, 1), encoding="utf-8")

    fd_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_fd.cpp"
    txt = fd_cpp.read_text(encoding="utf-8")
    old = (
        'extern "C" int\n'
        "xg_fd_xnu_issuser(void)\n"
        "{\n"
        "\treturn (kauth_cred_issuser(kauth_cred_get()));\n"
        "}\n"
    )
    new = (
        old
        + "\n"
        + 'extern "C" int\n'
        + "xg_fd_xnu_is_compositor(void)\n"
        + "{\n"
        + "\tchar nm[32] = { 0 };\n"
        + "\n"
        + "\tproc_selfname(nm, sizeof(nm));\n"
        + '\treturn (strcmp(nm, "WindowServer") == 0);\n'
        + "}\n"
    )
    assert old in txt, f"Expected xg_fd_xnu_issuser not found in {fd_cpp}"
    fd_cpp.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print("Applied ArrowWhatever 0028 WindowServer GuC HIGH priority privilege allowance.", flush=True)


def patch_gt_min_boot_arg(wtl_dir: Path):
    """Apply optional boot-arg xegfx_gt_min=<MHz> once when stage bring-up crosses stage 4 (P3)."""
    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    txt = kext_cpp.read_text(encoding="utf-8")

    old_inc = "#include <mach/kmod.h>\n"
    new_inc = "#include <mach/kmod.h>\n#include <pexpert/pexpert.h>\n"
    assert old_inc in txt, f"Expected kmod.h include not found in {kext_cpp}"
    txt = txt.replace(old_inc, new_inc, 1)

    old_fn = (
        "static int\n"
        "xegfx_stage_sysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req)\n"
        "{\n"
        "\tint v = gStage, err = sysctl_handle_int(nullptr, &v, 0, req);\n"
        "\n"
        "\tif (err || !req->newptr)\n"
        "\t\treturn err;\n"
        "\tif (v < 0 || v > 7)\n"
        "\t\treturn EINVAL;\n"
        "\tIOLockLock(gStageLock);\n"
        "\twhile (gStage < v) {\n"
        "\t\tint s = gStage + 1, rc = xg_run_stage(s);\n"
        "\t\tgResult[s] = rc;\n"
        "\t\tif (gResident)\n"
        "\t\t\tgResident->setProperty(\"XeGfxStage\", (unsigned long long)s, 32);\n"
        "\t\tif (rc < 0)\n"
        "\t\t\tbreak;\n"
        "\t\tgStage = s;\n"
        "\t}\n"
        "\tIOLockUnlock(gStageLock);\n"
        "\treturn 0;\n"
        "}\n"
    )
    new_fn = (
        "static void\n"
        "xg_apply_gt_min_boot_arg(int prev_stage, int cur_stage)\n"
        "{\n"
        "\tint gt_min = 0;\n"
        "\n"
        "\tif (prev_stage >= 4 || cur_stage < 4)\n"
        "\t\treturn;\n"
        "\tif (!PE_parse_boot_argn(\"xegfx_gt_min\", &gt_min, sizeof(gt_min)) || gt_min <= 0)\n"
        "\t\treturn;\n"
        "\tint gerr = xg_i915_gt_set_min((unsigned int)gt_min);\n"
        "\tIOLog(\"XeGfx: boot-arg xegfx_gt_min=%d -> %d\\n\", gt_min, gerr);\n"
        "}\n"
        "\n"
        "static int\n"
        "xegfx_stage_sysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req)\n"
        "{\n"
        "\tint v = gStage, err = sysctl_handle_int(nullptr, &v, 0, req);\n"
        "\n"
        "\tif (err || !req->newptr)\n"
        "\t\treturn err;\n"
        "\tif (v < 0 || v > 7)\n"
        "\t\treturn EINVAL;\n"
        "\tIOLockLock(gStageLock);\n"
        "\tint prev_stage = gStage;\n"
        "\twhile (gStage < v) {\n"
        "\t\tint s = gStage + 1, rc = xg_run_stage(s);\n"
        "\t\tgResult[s] = rc;\n"
        "\t\tif (gResident)\n"
        "\t\t\tgResident->setProperty(\"XeGfxStage\", (unsigned long long)s, 32);\n"
        "\t\tif (rc < 0)\n"
        "\t\t\tbreak;\n"
        "\t\tgStage = s;\n"
        "\t}\n"
        "\tint cur_stage = gStage;\n"
        "\tIOLockUnlock(gStageLock);\n"
        "\txg_apply_gt_min_boot_arg(prev_stage, cur_stage);\n"
        "\treturn 0;\n"
        "}\n"
    )
    assert old_fn in txt, f"Expected xegfx_stage_sysctl not found in {kext_cpp}"
    kext_cpp.write_text(txt.replace(old_fn, new_fn, 1), encoding="utf-8")
    print("Applied P3 boot-arg xegfx_gt_min=<MHz> stage-4 SLPC floor hook.", flush=True)


def patch_irqoff_boot_arg(wtl_dir: Path):
    """Port Fromnowon 0009: honor boot-arg xegfx.irqoff_check=0 via PE_parse_boot_argn to stop 20 ms timer wakeups."""
    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    txt = kext_cpp.read_text(encoding="utf-8")
    old = (
        '\t/* xegfx.irqoff_check=0 turns the checker off: N-290 passed with it, is its 20 ms wakeup the fix? */\n'
        '\tif (gIrqoffCall && !xg_env_has("xegfx.irqoff_check=0") && OSCompareAndSwap(0, 1, &gIrqoffArmed))\n'
        '\t\txg_irqoff_check(nullptr, nullptr);\n'
    )
    new = (
        '\t/* xegfx.irqoff_check=0 turns the checker off: N-290 passed with it, is its 20 ms wakeup the fix? */\n'
        '\tint irqoff_arg = 1;\n'
        '\t(void)PE_parse_boot_argn("xegfx.irqoff_check", &irqoff_arg, sizeof(irqoff_arg));\n'
        '\tif (gIrqoffCall && irqoff_arg != 0 && !xg_env_has("xegfx.irqoff_check=0") && OSCompareAndSwap(0, 1, &gIrqoffArmed))\n'
        '\t\txg_irqoff_check(nullptr, nullptr);\n'
    )
    assert old in txt, f"Expected gIrqoffCall anchor not found in {kext_cpp}"
    kext_cpp.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print("Applied Fromnowon 0009 boot-arg xegfx.irqoff_check=0 (stops 20 ms debug timer wakeup).", flush=True)


def patch_sandbox_xgdr(wtl_dir: Path):
    """Port Fromnowon 0012: per-process remote renderD open/close over IOKit 'XGDR' for App Sandbox / Chromium gpu.sb."""
    fd_h = wtl_dir / "shim" / "include" / "xg_fd.h"
    htxt = fd_h.read_text(encoding="utf-8")
    old_h1 = "int\txg_fd_inst_alloc(int slot);\n"
    new_h1 = "int\txg_fd_find_render_slot(void);\nint\txg_fd_inst_alloc(int slot);\n"
    assert old_h1 in htxt, f"Expected xg_fd_inst_alloc declaration not found in {fd_h}"
    htxt = htxt.replace(old_h1, new_h1, 1)

    old_h2 = "int\txg_fd_remote_ioctl(int minor, unsigned long cmd, unsigned long long uarg);\n"
    new_h2 = (
        old_h2
        + "int\txg_fd_remote_open(int *minor_out);\n"
        + "int\txg_fd_remote_close(int minor, int owner_pid);\n"
    )
    assert old_h2 in htxt, f"Expected xg_fd_remote_ioctl declaration not found in {fd_h}"
    fd_h.write_text(htxt.replace(old_h2, new_h2, 1), encoding="utf-8")

    fd_c = wtl_dir / "shim" / "src" / "fbsd" / "xg_fd.c"
    ctxt = fd_c.read_text(encoding="utf-8")
    old_c1 = "static struct xg_fd_cdev *xg_fd_slots[XG_FD_NCDEV];\n"
    new_c1 = old_c1 + "static int xg_fd_render_slot = -1;\n"
    assert old_c1 in ctxt, f"Expected xg_fd_slots not found in {fd_c}"
    ctxt = ctxt.replace(old_c1, new_c1, 1)

    old_c2 = (
        "\tLIST_INSERT_HEAD(&pdev->si_children, dev, si_siblings);\n"
        "\tdev_unlock();\n"
        "\t*cdev = dev;\n"
    )
    new_c2 = (
        "\tLIST_INSERT_HEAD(&pdev->si_children, dev, si_siblings);\n"
        "\tdev_unlock();\n"
        "\tif (strncmp(dev->si_name, \"dri/renderD\", 11) == 0) {\n"
        "\t\txg_fd_lock();\n"
        "\t\txg_fd_render_slot = xc->xc_slot;\n"
        "\t\txg_fd_unlock();\n"
        "\t}\n"
        "\t*cdev = dev;\n"
    )
    assert old_c2 in ctxt, f"Expected make_dev_alias_p insertion point not found in {fd_c}"
    ctxt = ctxt.replace(old_c2, new_c2, 1)

    old_c3 = "int\nxg_fd_inst_alloc(int slot)\n"
    new_c3 = (
        "int\n"
        "xg_fd_find_render_slot(void)\n"
        "{\n"
        "\tint slot, found = -1;\n"
        "\n"
        "\txg_fd_lock();\n"
        "\tif (xg_fd_render_slot >= 0 && xg_fd_render_slot < XG_FD_NCDEV) {\n"
        "\t\tstruct xg_fd_cdev *xc = xg_fd_slots[xg_fd_render_slot];\n"
        "\t\tif (xc != NULL && !xc->xc_gone)\n"
        "\t\t\tfound = xg_fd_render_slot;\n"
        "\t}\n"
        "\tif (found < 0) {\n"
        "\t\tfor (slot = 0; slot < XG_FD_NCDEV; slot++) {\n"
        "\t\t\tstruct xg_fd_cdev *xc = xg_fd_slots[slot];\n"
        "\t\t\tif (xc != NULL && !xc->xc_gone &&\n"
        "\t\t\t    (strncmp(xc->xc_cdev.si_name, \"dri/renderD\", 11) == 0 ||\n"
        "\t\t\t     strncmp(xc->xc_cdev.si_name, \"drm/128\", 7) == 0)) {\n"
        "\t\t\t\tfound = slot;\n"
        "\t\t\t\tbreak;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "\txg_fd_unlock();\n"
        "\treturn (found);\n"
        "}\n"
        "\n"
        + old_c3
    )
    assert old_c3 in ctxt, f"Expected xg_fd_inst_alloc definition not found in {fd_c}"
    fd_c.write_text(ctxt.replace(old_c3, new_c3, 1), encoding="utf-8")

    fd_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_fd.cpp"
    ptxt = fd_cpp.read_text(encoding="utf-8")
    old_p = (
        "/* what d_ioctl would get, with the copies ioctl(2) makes around it; only the opener may use an instance */\n"
        'extern "C" int\n'
        "xg_fd_remote_ioctl(int minor, unsigned long cmd, unsigned long long uarg)\n"
    )
    new_p = (
        "/* Open a renderD clone instance on behalf of a sandboxed process via IOKit 'XGDR' without devfs access. */\n"
        'extern "C" int\n'
        "xg_fd_remote_open(int *minor_out)\n"
        "{\n"
        "\tint slot = xg_fd_find_render_slot();\n"
        "\tint inst, error;\n"
        "\n"
        "\tif (slot < 0)\n"
        "\t\treturn (ENOENT);\n"
        "\tinst = xg_fd_inst_alloc(slot);\n"
        "\tif (inst < 0)\n"
        "\t\treturn (ENFILE);\n"
        "\terror = xg_fd_errno(xg_fd_dev_open(inst, FREAD | FWRITE));\n"
        "\tif (error != 0)\n"
        "\t\treturn (error);\n"
        "\tif (minor_out != NULL)\n"
        "\t\t*minor_out = XG_FD_INST_MINOR(inst, slot);\n"
        "\treturn (0);\n"
        "}\n"
        "\n"
        "/* Close an instance opened by xg_fd_remote_open (from explicit close or IOUserClient::clientClose). */\n"
        'extern "C" int\n'
        "xg_fd_remote_close(int minor, int owner_pid)\n"
        "{\n"
        "\tint inst = xg_fd_inst_of(xg_fd_makedev(0, minor));\n"
        "\n"
        "\tif (inst < 0)\n"
        "\t\treturn (EBADF);\n"
        "\tif (owner_pid <= 0 || xg_fd_inst_owner(inst) != owner_pid)\n"
        "\t\treturn (EBADF);\n"
        "\tIOLockLock(xg_fd_sel_lock);\n"
        "\tif (xg_fd_sels[inst].recorded)\n"
        "\t\tselthreadclear((struct selinfo *)xg_fd_sels[inst].si);\n"
        "\tbzero(&xg_fd_sels[inst], sizeof(xg_fd_sels[inst]));\n"
        "\tIOLockUnlock(xg_fd_sel_lock);\n"
        "\treturn (xg_fd_errno(xg_fd_dev_close(inst)));\n"
        "}\n"
        "\n"
        + old_p
    )
    assert old_p in ptxt, f"Expected xg_fd_remote_ioctl anchor not found in {fd_cpp}"
    fd_cpp.write_text(ptxt.replace(old_p, new_p, 1), encoding="utf-8")

    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    ktxt = kext_cpp.read_text(encoding="utf-8")
    old_k = (
        '\tif (name && name->isEqualTo("xgDrmIoctl") && p4) {\n'
        "\t\t*(int *)p4 = xg_fd_remote_ioctl((int)(uintptr_t)p1, (unsigned long)p2, (unsigned long long)(uintptr_t)p3);\n"
        "\t\treturn kIOReturnSuccess;\n"
        "\t}\n"
    )
    new_k = (
        old_k
        + '\tif (name && name->isEqualTo("xgDrmOpen") && p1 && p2) {\n'
        + "\t\t*(int *)p2 = xg_fd_remote_open((int *)p1);\n"
        + "\t\treturn kIOReturnSuccess;\n"
        + "\t}\n"
        + '\tif (name && name->isEqualTo("xgDrmClose") && p3) {\n'
        + "\t\t*(int *)p3 = xg_fd_remote_close((int)(uintptr_t)p1, (int)(uintptr_t)p2);\n"
        + "\t\treturn kIOReturnSuccess;\n"
        + "\t}\n"
    )
    assert old_k in ktxt, f"Expected xgDrmIoctl callPlatformFunction anchor not found in {kext_cpp}"
    kext_cpp.write_text(ktxt.replace(old_k, new_k, 1), encoding="utf-8")
    print("Applied Fromnowon 0012 sandbox XGDR remote open/close hooks (xgDrmOpen/xgDrmClose).", flush=True)


def patch_mtl_power_saving(wtl_dir: Path, drm_dir: Path):
    """Port upstream Linux 9d3d9776bd3b (MTL Render PG) and 4f7fad42aa1a (MTL SLPC Balancer/DCC) with boot-arg kill-switches (P1.1)."""
    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    ktxt = kext_cpp.read_text(encoding="utf-8")
    anchor = (
        "\tint gerr = xg_i915_gt_set_min((unsigned int)gt_min);\n"
        "\tIOLog(\"XeGfx: boot-arg xegfx_gt_min=%d -> %d\\n\", gt_min, gerr);\n"
        "}\n"
    )
    helpers = (
        anchor
        + "\n"
        + 'extern "C" int\n'
        + "xg_p11_rpg_enabled(void)\n"
        + "{\n"
        + "\tint en = 1;\n"
        + "\n"
        + "\tif (PE_parse_boot_argn(\"xegfx_rpg\", &en, sizeof(en)))\n"
        + "\t\ten = (en != 0);\n"
        + "\telse\n"
        + "\t\ten = 1;\n"
        + "\tIOLog(\"XeGfx: P1.1 MTL render-PG=%d (boot-arg xegfx_rpg)\\n\", en);\n"
        + "\treturn en;\n"
        + "}\n"
        + "\n"
        + 'extern "C" int\n'
        + "xg_p11_slpc_mtl_enabled(void)\n"
        + "{\n"
        + "\tint en = 1;\n"
        + "\n"
        + "\tif (PE_parse_boot_argn(\"xegfx_slpc_mtl\", &en, sizeof(en)))\n"
        + "\t\ten = (en != 0);\n"
        + "\telse\n"
        + "\t\ten = 1;\n"
        + "\tIOLog(\"XeGfx: P1.1 MTL SLPC balancer/DCC=%d (boot-arg xegfx_slpc_mtl)\\n\", en);\n"
        + "\treturn en;\n"
        + "}\n"
    )
    assert anchor in ktxt, f"Expected xg_apply_gt_min_boot_arg anchor not found in {kext_cpp}"
    kext_cpp.write_text(ktxt.replace(anchor, helpers, 1), encoding="utf-8")

    # 1. Upstream Linux 9d3d9776bd3b: restore GEN9_RENDER_PG_ENABLE on MTL (boot-arg xegfx_rpg=0 disables)
    rc6_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gt" / "intel_rc6.c"
    rtxt = rc6_c.read_text(encoding="utf-8")
    old_rc6 = (
        "\tif (IS_GFX_GT_IP_RANGE(gt, IP_VER(12, 70), IP_VER(12, 74)))\n"
        "\t\tpg_enable =\n"
        "\t\t\tGEN9_MEDIA_PG_ENABLE |\n"
        "\t\t\tGEN11_MEDIA_SAMPLER_PG_ENABLE;\n"
        "\telse\n"
        "\t\tpg_enable =\n"
        "\t\t\tGEN9_RENDER_PG_ENABLE |\n"
        "\t\t\tGEN9_MEDIA_PG_ENABLE |\n"
        "\t\t\tGEN11_MEDIA_SAMPLER_PG_ENABLE;\n"
    )
    new_rc6 = (
        "\t{\n"
        "\t\textern int xg_p11_rpg_enabled(void);\n"
        "\t\tif (IS_GFX_GT_IP_RANGE(gt, IP_VER(12, 70), IP_VER(12, 74)) && !xg_p11_rpg_enabled())\n"
        "\t\t\tpg_enable =\n"
        "\t\t\t\tGEN9_MEDIA_PG_ENABLE |\n"
        "\t\t\t\tGEN11_MEDIA_SAMPLER_PG_ENABLE;\n"
        "\t\telse\n"
        "\t\t\tpg_enable =\n"
        "\t\t\t\tGEN9_RENDER_PG_ENABLE |\n"
        "\t\t\t\tGEN9_MEDIA_PG_ENABLE |\n"
        "\t\t\t\tGEN11_MEDIA_SAMPLER_PG_ENABLE;\n"
        "\t}\n"
    )
    assert old_rc6 in rtxt, f"Expected MTL RPG WA block not found in {rc6_c}"
    rc6_c.write_text(rtxt.replace(old_rc6, new_rc6, 1), encoding="utf-8")

    # 2. Upstream Linux 4f7fad42aa1a: allow GuC SLPC Balancer & DCC on MTL+ (boot-arg xegfx_slpc_mtl=0 disables)
    slpc_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gt" / "uc" / "intel_guc_slpc.c"
    stxt = slpc_c.read_text(encoding="utf-8")
    old_slpc_fn = (
        "static void slpc_shared_data_reset(struct slpc_shared_data *data)\n"
        "{\n"
        "\tmemset(data, 0, sizeof(struct slpc_shared_data));\n"
        "\n"
        "\tdata->header.size = sizeof(struct slpc_shared_data);\n"
        "\n"
        "\t/* Enable only GTPERF task, disable others */\n"
        "\tslpc_mem_set_enabled(data, SLPC_PARAM_TASK_ENABLE_GTPERF,\n"
        "\t\t\t     SLPC_PARAM_TASK_DISABLE_GTPERF);\n"
        "\n"
        "\tslpc_mem_set_disabled(data, SLPC_PARAM_TASK_ENABLE_BALANCER,\n"
        "\t\t\t      SLPC_PARAM_TASK_DISABLE_BALANCER);\n"
        "\n"
        "\tslpc_mem_set_disabled(data, SLPC_PARAM_TASK_ENABLE_DCC,\n"
        "\t\t\t      SLPC_PARAM_TASK_DISABLE_DCC);\n"
        "}\n"
    )
    new_slpc_fn = (
        "static void slpc_shared_data_reset(struct intel_guc_slpc *slpc)\n"
        "{\n"
        "\textern int xg_p11_slpc_mtl_enabled(void);\n"
        "\tstruct drm_i915_private *i915 = slpc_to_i915(slpc);\n"
        "\tstruct slpc_shared_data *data = slpc->vaddr;\n"
        "\n"
        "\tmemset(data, 0, sizeof(struct slpc_shared_data));\n"
        "\n"
        "\tdata->header.size = sizeof(struct slpc_shared_data);\n"
        "\n"
        "\t/* Enable only GTPERF task, disable others */\n"
        "\tslpc_mem_set_enabled(data, SLPC_PARAM_TASK_ENABLE_GTPERF,\n"
        "\t\t\t     SLPC_PARAM_TASK_DISABLE_GTPERF);\n"
        "\n"
        "\tif (GRAPHICS_VER_FULL(i915) < IP_VER(12, 70) || !xg_p11_slpc_mtl_enabled()) {\n"
        "\t\tslpc_mem_set_disabled(data, SLPC_PARAM_TASK_ENABLE_BALANCER,\n"
        "\t\t\t\t      SLPC_PARAM_TASK_DISABLE_BALANCER);\n"
        "\n"
        "\t\tslpc_mem_set_disabled(data, SLPC_PARAM_TASK_ENABLE_DCC,\n"
        "\t\t\t\t      SLPC_PARAM_TASK_DISABLE_DCC);\n"
        "\t}\n"
        "}\n"
    )
    old_slpc_call = "\tslpc_shared_data_reset(slpc->vaddr);\n"
    new_slpc_call = "\tslpc_shared_data_reset(slpc);\n"
    assert old_slpc_fn in stxt, f"Expected slpc_shared_data_reset not found in {slpc_c}"
    assert stxt.count(old_slpc_call) == 1, f"Expected single slpc_shared_data_reset call site in {slpc_c}"
    stxt = stxt.replace(old_slpc_fn, new_slpc_fn, 1).replace(old_slpc_call, new_slpc_call, 1)
    slpc_c.write_text(stxt, encoding="utf-8")
    print("Applied P1.1 upstream Linux MTL Render PG (9d3d9776bd3b) + SLPC Balancer/DCC (4f7fad42aa1a).", flush=True)


def patch_vmap_prefault_and_kvcalloc(wtl_dir: Path):
    """
    Port two root-cause stability fixes to XeGfx core (zero new kernel symbols):
    1. WTLIntelGfx #26 (zdienos): IOKit populateDevicePager only faults the first page of each
       segment in a physical IOMemoryDescriptor, so a subsequent first access under lck_spin
       (e.g. GuC CT write on a coalesced multi-page shmem segment, whether n == 1 or n > 1)
       triggers a VF:5 page-fault panic. Pre-touch every page in thread context via non-foldable
       inline asm in xg_vm_map_ranges() and xg_vm_x_map_at() whenever size > PAGE_SIZE.
    2. ArrowWhatever 0028 (Mountainatic): xg_map_ranges() used kcalloc() for per-page arrays,
       falling into IOMallocContiguous above 1 page and shrinking max GEM mmap from 152 MB to
       48-64 MB under fragmentation. Use kvcalloc()/kvfree() (virtually contiguous).
    """
    vm_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_vm.cpp"
    txt = vm_cpp.read_text(encoding="utf-8")

    old_decl = (
        "static xg_vm_xmem_t\n"
        "xg_vm_map_ranges(task_t task, const unsigned long long *pa, const unsigned long long *len, unsigned int n, int cache,\n"
        "    int writable, unsigned long long *addr)\n"
        "{\n"
    )
    new_decl = (
        "/* WTLIntelGfx #26: fault every page of a multi-segment kernel mapping in thread context */\n"
        "static inline void\n"
        "xg_vm_prefault_kernel(mach_vm_address_t va, mach_vm_size_t size, int write_touch)\n"
        "{\n"
        "\tfor (mach_vm_size_t off = 0; off < size; off += PAGE_SIZE) {\n"
        "\t\tvolatile unsigned char *p = (volatile unsigned char *)(va + off);\n"
        "#if defined(__x86_64__)\n"
        "\t\tif (write_touch) {\n"
        "\t\t\t__asm__ __volatile__(\"lock; orb $0, (%0)\" : : \"r\"(p) : \"memory\", \"cc\");\n"
        "\t\t} else {\n"
        "\t\t\tunsigned char v;\n"
        "\t\t\t__asm__ __volatile__(\"movb (%1), %0\" : \"=q\"(v) : \"r\"(p) : \"memory\");\n"
        "\t\t\t(void)v;\n"
        "\t\t}\n"
        "#else\n"
        "\t\tunsigned char v = *p;\n"
        "\t\tif (write_touch)\n"
        "\t\t\t*p = v;\n"
        "#endif\n"
        "\t}\n"
        "}\n"
        "\n"
        + old_decl
    )
    assert old_decl in txt, f"Expected xg_vm_map_ranges definition not found in {vm_cpp}"
    txt = txt.replace(old_decl, new_decl, 1)

    old_map_ret = (
        "\tmap = md->createMappingInTask(task, 0, kIOMapAnywhere | xg_vm_cacheopt(cache) | (writable ? 0 : kIOMapReadOnly),\n"
        "\t    0, size);\n"
        "\tif (map == nullptr) {\n"
        "\t\tmd->release();\n"
        "\t\treturn nullptr;\n"
        "\t}\n"
        "\t*addr = map->getAddress();\n"
        "\treturn xg_vm_xnew(md, map);\n"
    )
    new_map_ret = (
        "\tmap = md->createMappingInTask(task, 0, kIOMapAnywhere | xg_vm_cacheopt(cache) | (writable ? 0 : kIOMapReadOnly),\n"
        "\t    0, size);\n"
        "\tif (map == nullptr) {\n"
        "\t\tmd->release();\n"
        "\t\treturn nullptr;\n"
        "\t}\n"
        "\tif (task == kernel_task && size > PAGE_SIZE)\n"
        "\t\txg_vm_prefault_kernel(map->getAddress(), size, writable && cache != XG_VM_CACHE_UC);\n"
        "\t*addr = map->getAddress();\n"
        "\treturn xg_vm_xnew(md, map);\n"
    )
    assert old_map_ret in txt, f"Expected xg_vm_map_ranges return block not found in {vm_cpp}"
    txt = txt.replace(old_map_ret, new_map_ret, 1)

    old_at_ret = (
        "\tmap = md->createMappingInTask(kernel_task, (mach_vm_address_t)va, kIOMapOverwrite | xg_vm_cacheopt(cache), 0,\n"
        "\t    ptoa_64(n));\n"
        "\tif (map == nullptr) {\n"
        "\t\tmd->release();\n"
        "\t\treturn nullptr;\n"
        "\t}\n"
        "\treturn xg_vm_xnew(md, map);\n"
    )
    new_at_ret = (
        "\tmap = md->createMappingInTask(kernel_task, (mach_vm_address_t)va, kIOMapOverwrite | xg_vm_cacheopt(cache), 0,\n"
        "\t    ptoa_64(n));\n"
        "\tif (map == nullptr) {\n"
        "\t\tmd->release();\n"
        "\t\treturn nullptr;\n"
        "\t}\n"
        "\tif (n > 1)\n"
        "\t\txg_vm_prefault_kernel((mach_vm_address_t)va, ptoa_64(n), cache != XG_VM_CACHE_UC);\n"
        "\treturn xg_vm_xnew(md, map);\n"
    )
    assert old_at_ret in txt, f"Expected xg_vm_x_map_at return block not found in {vm_cpp}"
    txt = txt.replace(old_at_ret, new_at_ret, 1)
    vm_cpp.write_text(txt, encoding="utf-8")

    map_c = wtl_dir / "xkpi" / "src" / "i915" / "xg_i915_map.c"
    mtxt = map_c.read_text(encoding="utf-8")
    old_alloc = (
        "\tpa = kcalloc(sgt->orig_nents, sizeof(*pa), GFP_KERNEL);\n"
        "\tlen = kcalloc(sgt->orig_nents, sizeof(*len), GFP_KERNEL);\n"
        "\tif (pa == NULL || len == NULL) {\n"
        "\t\tkfree(pa);\n"
        "\t\tkfree(len);\n"
        "\t\treturn -ENOMEM;\n"
        "\t}\n"
    )
    new_alloc = (
        "\tpa = kvcalloc(sgt->orig_nents, sizeof(*pa), GFP_KERNEL);\n"
        "\tlen = kvcalloc(sgt->orig_nents, sizeof(*len), GFP_KERNEL);\n"
        "\tif (pa == NULL || len == NULL) {\n"
        "\t\tkvfree(pa);\n"
        "\t\tkvfree(len);\n"
        "\t\treturn -ENOMEM;\n"
        "\t}\n"
    )
    assert old_alloc in mtxt, f"Expected kcalloc block not found in {map_c}"
    mtxt = mtxt.replace(old_alloc, new_alloc, 1)

    # Remaining 4 pairs (varying tab depths): stolen error, size!=0 error, mmap success, mmap ranges: cleanup
    mtxt, n_pairs = re.subn(
        r"^(\t+)kfree\(pa\);\n\1kfree\(len\);$",
        r"\1kvfree(pa);\n\1kvfree(len);",
        mtxt,
        flags=re.M,
    )
    assert n_pairs == 4, f"Expected 4 kfree(pa)/kfree(len) pairs in {map_c}, got {n_pairs}"
    assert "kcalloc(" not in mtxt, f"Unexpected kcalloc() remaining in {map_c}"
    assert "kfree(pa)" not in mtxt and "kfree(len)" not in mtxt, f"Unexpected kfree(pa/len) remaining in {map_c}"
    map_c.write_text(mtxt, encoding="utf-8")
    print("Applied WTLIntelGfx #26 vmap() prefault + ArrowWhatever 0028 kvcalloc() to XeGfx core.", flush=True)


def patch_surf_ticket_xegfx(wtl_dir: Path):
    """Port ArrowWhatever 0028 IOSurface import-by-ticket (xgSurfTicket + XG_DRM_IOCTL_SURF_EXPECT) to XeGfx core.

    Replaces per-page IOMemoryDescriptor::withAddressRange() userptr wiring (which leaks 100% of IOSurface
    backing pages into Owned physical footprint on macOS 26 Tahoe) with direct IOMemoryDescriptor range
    import handed over from XeGfxAccel sel=11. Zero new undefined kernel KPI symbols and zero non-xg symbols.
    """
    # 1. shim/include/xg_vm_xnu.h: declare xg_md_* and xg_current_task helpers
    vm_h = wtl_dir / "shim" / "include" / "xg_vm_xnu.h"
    htxt = vm_h.read_text(encoding="utf-8")
    old_h = "void xg_vm_x_flush(void *va, unsigned long long len);\n"
    new_h = (
        old_h
        + "\n"
        + "/* ArrowWhatever 0028: IOSurface IOMemoryDescriptor helpers for import-by-ticket */\n"
        + "void xg_md_retain(void *md);\n"
        + "void xg_md_drop(void *md, int prepared);\n"
        + "unsigned long long xg_md_length(void *md);\n"
        + "int xg_md_prepare_ranges(void *md, unsigned long long size, unsigned long long *pa, unsigned long long *len,\n"
        + "    unsigned int cap, unsigned int *n);\n"
        + "void *xg_current_task(void);\n"
    )
    assert old_h in htxt, f"Expected xg_vm_x_flush declaration not found in {vm_h}"
    vm_h.write_text(htxt.replace(old_h, new_h, 1), encoding="utf-8")

    # 2. shim/src/xnu/xg_vm.cpp: implement xg_md_* and xg_current_task
    vm_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_vm.cpp"
    vtxt = vm_cpp.read_text(encoding="utf-8")
    old_v = (
        'extern "C" void\n'
        "xg_vm_x_flush(void *va, unsigned long long len)\n"
        "{\n"
        "\tIOFlushProcessorCache(kernel_task, (IOVirtualAddress)va, (IOByteCount)len);\n"
        "}\n"
    )
    new_v = (
        old_v
        + "\n"
        + "/* ArrowWhatever 0028: IOSurface memory descriptors for import-by-ticket (xg_i915_map.c) */\n"
        + 'extern "C" void\n'
        + "xg_md_retain(void *md)\n"
        + "{\n"
        + "\tif (md != nullptr)\n"
        + "\t\t((IOMemoryDescriptor *)md)->retain();\n"
        + "}\n"
        + "\n"
        + 'extern "C" void\n'
        + "xg_md_drop(void *md, int prepared)\n"
        + "{\n"
        + "\tIOMemoryDescriptor *m = (IOMemoryDescriptor *)md;\n"
        + "\n"
        + "\tif (m == nullptr)\n"
        + "\t\treturn;\n"
        + "\tif (prepared)\n"
        + "\t\tm->complete();\n"
        + "\tm->release();\n"
        + "}\n"
        + "\n"
        + 'extern "C" unsigned long long\n'
        + "xg_md_length(void *md)\n"
        + "{\n"
        + "\treturn md != nullptr ? (unsigned long long)((IOMemoryDescriptor *)md)->getLength() : 0;\n"
        + "}\n"
        + "\n"
        + 'extern "C" int\n'
        + "xg_md_prepare_ranges(void *md, unsigned long long size, unsigned long long *pa, unsigned long long *len,\n"
        + "    unsigned int cap, unsigned int *np)\n"
        + "{\n"
        + "\tIOMemoryDescriptor *m = (IOMemoryDescriptor *)md;\n"
        + "\tunsigned long long off = 0;\n"
        + "\tunsigned int n = 0;\n"
        + "\n"
        + "\t*np = 0;\n"
        + "\tif (m == nullptr || size == 0 || cap == 0 || m->prepare() != kIOReturnSuccess)\n"
        + "\t\treturn -1;\n"
        + "\twhile (off < size) {\n"
        + "\t\tIOByteCount seg = 0;\n"
        + "\t\taddr64_t p = m->getPhysicalSegment((IOByteCount)off, &seg, kIOMemoryMapperNone);\n"
        + "\n"
        + "\t\tif (p == 0 || seg == 0)\n"
        + "\t\t\tbreak;\n"
        + "\t\tif (seg > size - off)\n"
        + "\t\t\tseg = (IOByteCount)(size - off);\n"
        + "\t\tif (n > 0 && pa[n - 1] + len[n - 1] == p)\n"
        + "\t\t\tlen[n - 1] += seg;\n"
        + "\t\telse {\n"
        + "\t\t\tif (n == cap)\n"
        + "\t\t\t\tbreak;\n"
        + "\t\t\tpa[n] = p;\n"
        + "\t\t\tlen[n++] = seg;\n"
        + "\t\t}\n"
        + "\t\toff += seg;\n"
        + "\t}\n"
        + "\tif (off < size) {\n"
        + "\t\tm->complete();\n"
        + "\t\treturn -1;\n"
        + "\t}\n"
        + "\t*np = n;\n"
        + "\treturn 0;\n"
        + "}\n"
        + "\n"
        + 'extern "C" void *\n'
        + "xg_current_task(void)\n"
        + "{\n"
        + "\treturn (void *)current_task();\n"
        + "}\n"
    )
    assert old_v in vtxt, f"Expected xg_vm_x_flush definition not found in {vm_cpp}"
    vm_cpp.write_text(vtxt.replace(old_v, new_v, 1), encoding="utf-8")

    # 3. shim/src/fbsd/xg_fd.c: intercept DRM_IOCTL_I915_GEM_USERPTR ('d' 0x73, 24 bytes) via xg_fd_map_ioctl
    fd_c = wtl_dir / "shim" / "src" / "fbsd" / "xg_fd.c"
    ftxt = fd_c.read_text(encoding="utf-8")
    old_f = (
        "\t/* group 'N', plus DRM_IOCTL_GET_PCIINFO ('d' 0x15), which drm-kmod declares but does not implement */\n"
        "\tif ((IOCGROUP(cmd) == 'N' || (IOCGROUP(cmd) == 'd' && (cmd & 0xff) == 0x15)) && xg_fd_map_ioctl != NULL &&\n"
    )
    new_f = (
        "\t/* group 'N', plus DRM_IOCTL_GET_PCIINFO ('d' 0x15), and DRM_IOCTL_I915_GEM_USERPTR ('d' 0x73, 24B)\n"
        "\t * for ArrowWhatever 0028 announced IOSurface ticket imports (ENOTTY falls through to i915 userptr). */\n"
        "\tif ((IOCGROUP(cmd) == 'N' || (IOCGROUP(cmd) == 'd' && (cmd & 0xff) == 0x15) ||\n"
        "\t    (IOCGROUP(cmd) == 'd' && (cmd & 0xff) == 0x73 && IOCPARM_LEN(cmd) == 24)) && xg_fd_map_ioctl != NULL &&\n"
    )
    assert old_f in ftxt, f"Expected xg_fd_map_ioctl dispatch not found in {fd_c}"
    fd_c.write_text(ftxt.replace(old_f, new_f, 1), encoding="utf-8")

    # 4. shim/src/xnu/xg_kext.cpp: handle "xgSurfTicket" callPlatformFunction on XeGfxResident
    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    ktxt = kext_cpp.read_text(encoding="utf-8")
    old_k_hdr = '/* "xgDrmIoctl" (minor, cmd, user arg, int *errno): DRM for WindowServer, through XeGfxAccel\'s user client */\n'
    new_k_hdr = (
        'extern "C" int xg_surf_ticket(void *md, void *task, unsigned int *ticket, unsigned long long *size);\n'
        + old_k_hdr
    )
    assert old_k_hdr in ktxt, f"Expected callPlatformFunction header comment not found in {kext_cpp}"
    ktxt = ktxt.replace(old_k_hdr, new_k_hdr, 1)

    old_k_fn = (
        '\tif (name && name->isEqualTo("xgDrmClose") && p3) {\n'
        "\t\t*(int *)p3 = xg_fd_remote_close((int)(uintptr_t)p1, (int)(uintptr_t)p2);\n"
        "\t\treturn kIOReturnSuccess;\n"
        "\t}\n"
    )
    new_k_fn = (
        old_k_fn
        + '\tif (name && name->isEqualTo("xgSurfTicket") && p1 && p2 && p3 && p4) {\n'
        + "\t\tint err = xg_surf_ticket(p1, p2, (unsigned int *)p3, (unsigned long long *)p4);\n"
        + "\t\treturn (err == 0 ? kIOReturnSuccess : err == -ENOMEM ? kIOReturnNoMemory : kIOReturnBadArgument);\n"
        + "\t}\n"
    )
    assert old_k_fn in ktxt, f"Expected xgDrmClose callPlatformFunction hook not found in {kext_cpp}"
    kext_cpp.write_text(ktxt.replace(old_k_fn, new_k_fn, 1), encoding="utf-8")

    # 5. xkpi/src/i915/xg_i915_map.c: ticket table, SURF_EXPECT ('N' 0x4A), xg_surf_ops, xg_surf_userptr, xg_surf_close
    map_c = wtl_dir / "xkpi" / "src" / "i915" / "xg_i915_map.c"
    mtxt = map_c.read_text(encoding="utf-8")
    old_m_anchor = "/* the PCI identity libdrm reads on the BSDs and Darwin to enumerate devices (drmParsePciBusInfo) */\n"
    surf_code = (
        "/*\n"
        " * ArrowWhatever 0028: import an IOSurface by its kernel IOMemoryDescriptor instead of\n"
        " * IOMemoryDescriptor::withAddressRange() userptr wiring (which leaks 100% of backing pages on macOS 26).\n"
        " */\n"
        "struct xg_drm_surf_expect {\n"
        "\tu32\tticket;\n"
        "\tu32\tpad;\n"
        "\tu64\tuser_ptr;\n"
        "\tu64\tuser_size;\n"
        "};\n"
        "#define XG_DRM_IOCTL_SURF_EXPECT\t_IOW('N', 0x4A, struct xg_drm_surf_expect)\n"
        "\n"
        "struct xg_ticket {\n"
        "\tstruct list_head\tlink;\n"
        "\tu32\t\t\tid;\n"
        "\tvoid\t\t\t*task;\n"
        "\tvoid\t\t\t*md;\n"
        "\tu64\t\t\tsize;\n"
        "\tu64\t\t\tborn;\n"
        "\tvoid\t\t\t*key;\n"
        "\tu64\t\t\tuser_ptr, user_size;\n"
        "};\n"
        "struct xg_surfobj {\n"
        "\tstruct list_head\t\tlink;\n"
        "\tstruct drm_i915_gem_object\t*obj;\n"
        "\tvoid\t\t\t\t*md;\n"
        "\tu64\t\t\t\t*pa, *len;\n"
        "\tunsigned int\t\t\tn;\n"
        "};\n"
        "static LIST_HEAD(xg_tickets);\n"
        "static LIST_HEAD(xg_expects);\n"
        "static LIST_HEAD(xg_surfobjs);\n"
        "static DEFINE_MUTEX(xg_surf_lock);\n"
        "static u32 xg_ticket_next;\n"
        "static u64 xg_surf_imports, xg_surf_pages, xg_surf_ns, xg_surf_ranges, xg_surf_frees, xg_surf_live, xg_surf_fail;\n"
        "\n"
        "static void\n"
        "xg_surf_expire_locked(u64 now, struct list_head *stale)\n"
        "{\n"
        "\tstruct xg_ticket *e, *et;\n"
        "\n"
        "\tlist_for_each_entry_safe(e, et, &xg_tickets, link)\n"
        "\t\tif (now > e->born && now - e->born > 2000000000ull)\n"
        "\t\t\tlist_move(&e->link, stale);\n"
        "\tlist_for_each_entry_safe(e, et, &xg_expects, link)\n"
        "\t\tif (now > e->born && now - e->born > 2000000000ull)\n"
        "\t\t\tlist_move(&e->link, stale);\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_surf_drop_list(struct list_head *l)\n"
        "{\n"
        "\tstruct xg_ticket *e, *et;\n"
        "\n"
        "\tlist_for_each_entry_safe(e, et, l, link) {\n"
        "\t\tlist_del(&e->link);\n"
        "\t\txg_md_drop(e->md, 0);\n"
        "\t\tkfree(e);\n"
        "\t}\n"
        "}\n"
        "\n"
        "int\n"
        "xg_surf_ticket(void *md, void *task, unsigned int *ticket, unsigned long long *size)\n"
        "{\n"
        "\tstruct xg_ticket *t;\n"
        "\tu64 now;\n"
        "\tLIST_HEAD(stale);\n"
        "\tu64 len;\n"
        "\n"
        "\tif (md == NULL || task == NULL || ticket == NULL || size == NULL)\n"
        "\t\treturn -EINVAL;\n"
        "\tlen = xg_md_length(md);\n"
        "\tif (len == 0 || len > (4ull << 30))\n"
        "\t\treturn -EINVAL;\n"
        "\tt = kzalloc(sizeof(*t), GFP_KERNEL);\n"
        "\tif (t == NULL)\n"
        "\t\treturn -ENOMEM;\n"
        "\txg_md_retain(md);\n"
        "\tt->md = md;\n"
        "\tt->task = task;\n"
        "\tt->size = round_up(len, PAGE_SIZE);\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tnow = ktime_get_ns();\n"
        "\tt->born = now;\n"
        "\txg_surf_expire_locked(now, &stale);\n"
        "\tif (++xg_ticket_next == 0)\n"
        "\t\txg_ticket_next = 1;\n"
        "\tt->id = xg_ticket_next;\n"
        "\tlist_add_tail(&t->link, &xg_tickets);\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\txg_surf_drop_list(&stale);\n"
        "\t*ticket = t->id;\n"
        "\t*size = t->size;\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static int\n"
        "xg_surf_expect(void *key, struct xg_drm_surf_expect *a)\n"
        "{\n"
        "\tstruct xg_ticket *t = NULL, *e;\n"
        "\tvoid *task = xg_current_task();\n"
        "\n"
        "\tif (a->user_ptr == 0 || a->user_size == 0 || (a->user_ptr & (PAGE_SIZE - 1)) || (a->user_size & (PAGE_SIZE - 1)))\n"
        "\t\treturn -EINVAL;\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tlist_for_each_entry(e, &xg_tickets, link)\n"
        "\t\tif (e->id == a->ticket && e->task == task) {\n"
        "\t\t\tt = e;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\tif (t != NULL && a->user_size <= t->size) {\n"
        "\t\tt->key = key;\n"
        "\t\tt->user_ptr = a->user_ptr;\n"
        "\t\tt->user_size = a->user_size;\n"
        "\t\tt->born = ktime_get_ns();\n"
        "\t\tlist_move_tail(&t->link, &xg_expects);\n"
        "\t\tmutex_unlock(&xg_surf_lock);\n"
        "\t\treturn 0;\n"
        "\t}\n"
        "\tif (t != NULL)\n"
        "\t\tlist_del(&t->link);\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\tif (t != NULL) {\n"
        "\t\txg_md_drop(t->md, 0);\n"
        "\t\tkfree(t);\n"
        "\t\treturn -E2BIG;\n"
        "\t}\n"
        "\treturn -ENOENT;\n"
        "}\n"
        "\n"
        "static struct xg_surfobj *\n"
        "xg_surfobj_find(struct drm_i915_gem_object *obj)\n"
        "{\n"
        "\tstruct xg_surfobj *so, *found = NULL;\n"
        "\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tlist_for_each_entry(so, &xg_surfobjs, link)\n"
        "\t\tif (so->obj == obj) {\n"
        "\t\t\tfound = so;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\treturn found;\n"
        "}\n"
        "\n"
        "static int\n"
        "xg_surf_get_pages(struct drm_i915_gem_object *obj)\n"
        "{\n"
        "\tstruct xg_surfobj *so = xg_surfobj_find(obj);\n"
        "\tstruct scatterlist *sg;\n"
        "\tstruct sg_table *st;\n"
        "\tunsigned int i;\n"
        "\n"
        "\tif (so == NULL)\n"
        "\t\treturn -ENODEV;\n"
        "\tst = kmalloc(sizeof(*st), GFP_KERNEL);\n"
        "\tif (st == NULL)\n"
        "\t\treturn -ENOMEM;\n"
        "\tif (sg_alloc_table(st, so->n, GFP_KERNEL)) {\n"
        "\t\tkfree(st);\n"
        "\t\treturn -ENOMEM;\n"
        "\t}\n"
        "\tfor_each_sg(st->sgl, sg, so->n, i) {\n"
        "\t\tsg->offset = 0;\n"
        "\t\tsg->length = (unsigned int)so->len[i];\n"
        "\t\tsg_dma_address(sg) = (dma_addr_t)so->pa[i];\n"
        "\t\tsg_dma_len(sg) = (unsigned int)so->len[i];\n"
        "\t}\n"
        "\t__i915_gem_object_set_pages(obj, st);\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_surf_put_pages(struct drm_i915_gem_object *obj, struct sg_table *pages)\n"
        "{\n"
        "\tsg_free_table(pages);\n"
        "\tkfree(pages);\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_surf_release(struct drm_i915_gem_object *obj)\n"
        "{\n"
        "\tstruct xg_surfobj *so = NULL, *e;\n"
        "\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tlist_for_each_entry(e, &xg_surfobjs, link)\n"
        "\t\tif (e->obj == obj) {\n"
        "\t\t\tlist_del(&e->link);\n"
        "\t\t\tso = e;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\tif (so == NULL)\n"
        "\t\treturn;\n"
        "\txg_md_drop(so->md, 1);\n"
        "\tkvfree(so->pa);\n"
        "\tkvfree(so->len);\n"
        "\tkfree(so);\n"
        "\txg_surf_frees++;\n"
        "\txg_surf_live--;\n"
        "}\n"
        "\n"
        "static const struct drm_i915_gem_object_ops xg_surf_ops = {\n"
        "\t.name = \"xg_iosurface\",\n"
        "\t.get_pages = xg_surf_get_pages,\n"
        "\t.put_pages = xg_surf_put_pages,\n"
        "\t.release = xg_surf_release,\n"
        "};\n"
        "\n"
        "static int\n"
        "xg_surf_userptr(struct file *filp, void *key, struct drm_i915_gem_userptr *u)\n"
        "{\n"
        "\tstatic struct lock_class_key lock_class;\n"
        "\tstruct drm_file *file = filp->private_data;\n"
        "\tstruct drm_device *dev = file->minor->dev;\n"
        "\tstruct xg_ticket *t = NULL, *e;\n"
        "\tstruct drm_i915_gem_object *obj;\n"
        "\tstruct xg_surfobj *so;\n"
        "\tconst u64 t0 = ktime_get_ns();\n"
        "\tunsigned int npages, n = 0;\n"
        "\tu32 handle = 0;\n"
        "\tint err;\n"
        "\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tlist_for_each_entry(e, &xg_expects, link)\n"
        "\t\tif (e->key == key && e->user_ptr == u->user_ptr && e->user_size == u->user_size) {\n"
        "\t\t\tlist_del(&e->link);\n"
        "\t\t\tt = e;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\tif (t == NULL)\n"
        "\t\treturn -ENOENT;\n"
        "\tnpages = (unsigned int)(t->user_size >> PAGE_SHIFT);\n"
        "\tso = kzalloc(sizeof(*so), GFP_KERNEL);\n"
        "\tif (so != NULL) {\n"
        "\t\tso->pa = kvcalloc(npages, sizeof(*so->pa), GFP_KERNEL);\n"
        "\t\tso->len = kvcalloc(npages, sizeof(*so->len), GFP_KERNEL);\n"
        "\t}\n"
        "\tif (so == NULL || so->pa == NULL || so->len == NULL ||\n"
        "\t    xg_md_prepare_ranges(t->md, t->user_size, so->pa, so->len, npages, &n) != 0) {\n"
        "\t\tif (so != NULL) {\n"
        "\t\t\tkvfree(so->pa);\n"
        "\t\t\tkvfree(so->len);\n"
        "\t\t\tkfree(so);\n"
        "\t\t}\n"
        "\t\txg_md_drop(t->md, 0);\n"
        "\t\tkfree(t);\n"
        "\t\txg_surf_fail++;\n"
        "\t\treturn -ENOENT;\n"
        "\t}\n"
        "\tso->md = t->md;\n"
        "\tso->n = n;\n"
        "\tkfree(t);\n"
        "\tobj = i915_gem_object_alloc();\n"
        "\tif (obj == NULL) {\n"
        "\t\txg_md_drop(so->md, 1);\n"
        "\t\tkvfree(so->pa);\n"
        "\t\tkvfree(so->len);\n"
        "\t\tkfree(so);\n"
        "\t\txg_surf_fail++;\n"
        "\t\treturn -ENOMEM;\n"
        "\t}\n"
        "\tdrm_gem_private_object_init(dev, &obj->base, ((u64)npages) << PAGE_SHIFT);\n"
        "\ti915_gem_object_init(obj, &xg_surf_ops, &lock_class, I915_BO_ALLOC_USER);\n"
        "\tobj->mem_flags = 0;\n"
        "\tobj->read_domains = I915_GEM_DOMAIN_CPU | I915_GEM_DOMAIN_GTT;\n"
        "\tobj->write_domain = 0;\n"
        "\ti915_gem_object_set_cache_coherency(obj, I915_CACHE_LLC);\n"
        "\tif (u->flags & I915_USERPTR_READ_ONLY)\n"
        "\t\ti915_gem_object_set_readonly(obj);\n"
        "\tso->obj = obj;\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tlist_add_tail(&so->link, &xg_surfobjs);\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\txg_surf_live++;\n"
        "\terr = drm_gem_handle_create(file, &obj->base, &handle);\n"
        "\ti915_gem_object_put(obj);\n"
        "\tif (err) {\n"
        "\t\txg_surf_fail++;\n"
        "\t\treturn err;\n"
        "\t}\n"
        "\tu->handle = handle;\n"
        "\txg_surf_imports++;\n"
        "\txg_surf_pages += npages;\n"
        "\txg_surf_ranges += n;\n"
        "\txg_surf_ns += ktime_get_ns() - t0;\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_surf_close(void *key)\n"
        "{\n"
        "\tstruct xg_ticket *e, *et;\n"
        "\tLIST_HEAD(gone);\n"
        "\n"
        "\tmutex_lock(&xg_surf_lock);\n"
        "\tlist_for_each_entry_safe(e, et, &xg_expects, link)\n"
        "\t\tif (e->key == key)\n"
        "\t\t\tlist_move(&e->link, &gone);\n"
        "\tmutex_unlock(&xg_surf_lock);\n"
        "\txg_surf_drop_list(&gone);\n"
        "}\n"
        "\n"
    )
    assert old_m_anchor in mtxt, f"Expected xg_pciinfo anchor not found in {map_c}"
    mtxt = mtxt.replace(old_m_anchor, surf_code + old_m_anchor, 1)

    old_m_ioctl = (
        "\telse if (cmd == DRM_IOCTL_GET_PCIINFO)\n"
        "\t\terr = xg_pciinfo(lfile, data);\n"
    )
    new_m_ioctl = (
        old_m_ioctl
        + "\telse if (cmd == XG_DRM_IOCTL_SURF_EXPECT)\n"
        + "\t\terr = xg_surf_expect(key, data);\n"
        + "\telse if (cmd == DRM_IOCTL_I915_GEM_USERPTR) {\n"
        + "\t\tif (list_empty(&xg_expects))\n"
        + "\t\t\treturn ENOTTY;\n"
        + "\t\terr = xg_surf_userptr(lfile, key, data);\n"
        + "\t\tif (err == -ENOENT)\n"
        + "\t\t\treturn ENOTTY;\n"
        + "\t}\n"
    )
    assert old_m_ioctl in mtxt, f"Expected xg_map_ioctl dispatch not found in {map_c}"
    mtxt = mtxt.replace(old_m_ioctl, new_m_ioctl, 1)

    old_m_close = (
        "\tlist_for_each_entry_safe(m, t, &dead, link)\n"
        "\t\txg_map_free(m);\n"
        "}\n"
    )
    new_m_close = (
        "\tlist_for_each_entry_safe(m, t, &dead, link)\n"
        "\t\txg_map_free(m);\n"
        "\txg_surf_close(key);\n"
        "}\n"
    )
    assert old_m_close in mtxt, f"Expected xg_map_close tail not found in {map_c}"
    mtxt = mtxt.replace(old_m_close, new_m_close, 1)

    map_c.write_text(mtxt, encoding="utf-8")
    print("Applied ArrowWhatever 0028 xgSurfTicket + SURF_EXPECT IOSurface import to XeGfx core.", flush=True)


def patch_media_gt1(wtl_dir: Path, drm_dir: Path):
    """
    Port Fromnowon 0030: standalone Media GT1 (VCS/VECS/GSC + HuC) behind one-shot NVRAM fuse xegfx-media-gt,
    vmap() Write-Combining honor + initial cache flush (Wa_22016122933), GT_MEDIA SLPC shared-page clflush,
    and embedded mtl_huc_gsc.bin + mtl_gsc_1.bin firmware. Uses zero new undefined KPI symbols.
    """
    # 1. shim/include/xg_i915.h: report GT1 firmware & HuC auth state
    hdr = wtl_dir / "shim" / "include" / "xg_i915.h"
    htxt = hdr.read_text(encoding="utf-8")
    old_h = "\tint\t\trender_minor;\t/* -1 without a render node */\n};\n"
    new_h = (
        "\tint\t\trender_minor;\t/* -1 without a render node */\n"
        "\t/* XeGfx M1: GT 1 (media), -1 when it was not brought up */\n"
        "\tint\t\tmedia_guc_status;\n"
        "\tint\t\tmedia_huc_status;\n"
        "\tint\t\tmedia_gsc_status;\n"
        "\tint\t\tmedia_guc_submission;\n"
        "\tint\t\tmedia_huc_auth;\t/* bit 0: clear media (GuC), bit 1: PXP (GSC) */\n"
        "};\n"
    )
    assert old_h in htxt, f"Expected xg_i915_state tail not found in {hdr}"
    hdr.write_text(htxt.replace(old_h, new_h, 1), encoding="utf-8")

    # 2. xkpi/src/i915/xg_i915_exec.c: populate GT1 state in xg_i915_state()
    exec_c = wtl_dir / "xkpi" / "src" / "i915" / "xg_i915_exec.c"
    etxt = exec_c.read_text(encoding="utf-8")
    old_einc = '#include "gt/uc/intel_uc.h"\n'
    new_einc = '#include "gt/uc/intel_uc.h"\n#include "gt/uc/intel_huc.h"\n'
    assert old_einc in etxt, f"Expected intel_uc.h include not found in {exec_c}"
    etxt = etxt.replace(old_einc, new_einc, 1)

    old_eloop = (
        "\tmemset(st, 0, sizeof(*st));\n"
        "\tst->render_minor = -1;\n"
        "\tif ((i915 = xg_i915_find(&pdev)) == NULL)\n"
        "\t\treturn (-ENODEV);\n"
        "\tfor_each_gt(gt, i915, id) {\n"
        "\t\tst->gts++;\n"
        "\t\tif (intel_gt_is_wedged(gt))\n"
        "\t\t\tst->wedged |= 1 << id;\n"
        "\t}\n"
    )
    new_eloop = (
        "\tmemset(st, 0, sizeof(*st));\n"
        "\tst->render_minor = -1;\n"
        "\tst->media_guc_status = -1;\n"
        "\tst->media_huc_status = -1;\n"
        "\tst->media_gsc_status = -1;\n"
        "\tif ((i915 = xg_i915_find(&pdev)) == NULL)\n"
        "\t\treturn (-ENODEV);\n"
        "\tfor_each_gt(gt, i915, id) {\n"
        "\t\tst->gts++;\n"
        "\t\tif (intel_gt_is_wedged(gt))\n"
        "\t\t\tst->wedged |= 1 << id;\n"
        "\t\tif (gt->type == GT_MEDIA) {\n"
        "\t\t\tst->media_guc_status = __intel_uc_fw_status(&gt->uc.guc.fw);\n"
        "\t\t\tst->media_huc_status = __intel_uc_fw_status(&gt->uc.huc.fw);\n"
        "\t\t\tst->media_gsc_status = __intel_uc_fw_status(&gt->uc.gsc.fw);\n"
        "\t\t\tst->media_guc_submission = intel_uc_uses_guc_submission(&gt->uc);\n"
        "\t\t\tst->media_huc_auth = (intel_huc_is_authenticated(&gt->uc.huc, INTEL_HUC_AUTH_BY_GUC) ? 1 : 0) |\n"
        "\t\t\t\t(intel_huc_is_authenticated(&gt->uc.huc, INTEL_HUC_AUTH_BY_GSC) ? 2 : 0);\n"
        "\t\t}\n"
        "\t}\n"
    )
    assert old_eloop in etxt, f"Expected for_each_gt loop not found in {exec_c}"
    exec_c.write_text(etxt.replace(old_eloop, new_eloop, 1), encoding="utf-8")

    # 3. shim/src/xnu/xg_kext.cpp: one-shot NVRAM fuse xegfx-media-gt + XeGfxGt media fields
    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    ktxt = kext_cpp.read_text(encoding="utf-8")

    old_kvars = "char xg_env[512];\n"
    new_kvars = (
        "char xg_env[512];\n"
        "/* XeGfx M1: NVRAM xegfx-media-gt fuse (1=one-shot->2 before GT1, 3=keep on, 0/2/absent=off) */\n"
        "static uint32_t gMediaGate = 0xffffffffu;\n"
        "static bool gMediaOn;\n"
        "static void xg_media_gate(void);\n"
    )
    assert old_kvars in ktxt, f"Expected xg_env decl not found in {kext_cpp}"
    ktxt = ktxt.replace(old_kvars, new_kvars, 1)

    old_kdict = (
        "\tOSDictionary *d = OSDictionary::withCapacity(10);\n"
    )
    new_kdict = (
        "\tOSDictionary *d = OSDictionary::withCapacity(20);\n"
    )
    assert old_kdict in ktxt, f"Expected XeGfxGt OSDictionary capacity not found in {kext_cpp}"
    ktxt = ktxt.replace(old_kdict, new_kdict, 1)

    old_kpub = (
        '\t\txg_put(d, "render-minor", (uint32_t)st.render_minor);\n'
        '\t\txg_put(d, "gtawake-gts", (uint32_t)awake);\n'
    )
    new_kpub = (
        '\t\txg_put(d, "render-minor", (uint32_t)st.render_minor);\n'
        '\t\txg_put(d, "media-gate", gMediaGate);\n'
        '\t\txg_put(d, "media-gt-on", gMediaOn ? 1 : 0, 8);\n'
        '\t\txg_put(d, "media-guc-fw-status", (uint32_t)st.media_guc_status);\n'
        '\t\txg_put(d, "media-huc-fw-status", (uint32_t)st.media_huc_status);\n'
        '\t\txg_put(d, "media-gsc-fw-status", (uint32_t)st.media_gsc_status);\n'
        '\t\txg_put(d, "media-guc-submission", (uint32_t)st.media_guc_submission, 8);\n'
        '\t\txg_put(d, "media-huc-auth", (uint32_t)st.media_huc_auth, 8);\n'
        '\t\txg_put(d, "gtawake-gts", (uint32_t)awake);\n'
    )
    assert old_kpub in ktxt, f"Expected XeGfxGt publish anchor not found in {kext_cpp}"
    ktxt = ktxt.replace(old_kpub, new_kpub, 1)

    old_kstage = (
        "\t} else if (s == 4 && (rc = xg_fbmove_stage4()) < 0) {\n"
        "\t\t/* the framebuffer is in the GuC area and was not moved: i915 does not start (see xg_fbmove_stage4) */\n"
        "\t} else {\n"
        "\t\txg_start_stage(s);\n"
    )
    new_kstage = (
        "\t} else if (s == 4 && (rc = xg_fbmove_stage4()) < 0) {\n"
        "\t\t/* the framebuffer is in the GuC area and was not moved: i915 does not start (see xg_fbmove_stage4) */\n"
        "\t} else {\n"
        "\t\tif (s == 4)\n"
        "\t\t\txg_media_gate();\n"
        "\t\txg_start_stage(s);\n"
    )
    assert old_kstage in ktxt, f"Expected xg_start_stage(s) anchor not found in {kext_cpp}"
    ktxt = ktxt.replace(old_kstage, new_kstage, 1)

    media_gate_impl = (
        "/* XeGfx M1: zero-new-KPI-symbol NVRAM u32 helpers (uses existing OSData::withBytes / OSNumber::withNumber / safeMetaCast) */\n"
        "static const OSMetaClass *\n"
        "xg_osdata_mc(void)\n"
        "{\n"
        "\tstatic const OSMetaClass *mc = nullptr;\n"
        "\tif (mc == nullptr) {\n"
        "\t\tuint8_t z = 0;\n"
        "\t\tif (OSData *tmp = OSData::withBytes(&z, 1)) {\n"
        "\t\t\tmc = tmp->getMetaClass();\n"
        "\t\t\ttmp->release();\n"
        "\t\t}\n"
        "\t}\n"
        "\treturn mc;\n"
        "}\n"
        "\n"
        "static const OSMetaClass *\n"
        "xg_osnum_mc(void)\n"
        "{\n"
        "\tstatic const OSMetaClass *mc = nullptr;\n"
        "\tif (mc == nullptr) {\n"
        "\t\tif (OSNumber *tmp = OSNumber::withNumber((uint64_t)0, 32)) {\n"
        "\t\t\tmc = tmp->getMetaClass();\n"
        "\t\t\ttmp->release();\n"
        "\t\t}\n"
        "\t}\n"
        "\treturn mc;\n"
        "}\n"
        "\n"
        "static uint32_t\n"
        "xg_nvram_u32(const char *key, uint32_t dflt)\n"
        "{\n"
        "\tIORegistryEntry *o = IORegistryEntry::fromPath(\"/options\", gIODTPlane);\n"
        "\tuint32_t val = dflt;\n"
        "\tif (o == nullptr)\n"
        "\t\treturn dflt;\n"
        "\tif (OSObject *v = o->copyProperty(key)) {\n"
        "\t\tconst OSMetaClass *nmc = xg_osnum_mc();\n"
        "\t\tconst OSMetaClass *dmc = xg_osdata_mc();\n"
        "\t\tif (nmc && OSMetaClassBase::safeMetaCast(v, nmc)) {\n"
        "\t\t\tval = static_cast<OSNumber *>(v)->unsigned32BitValue();\n"
        "\t\t} else if (dmc && OSMetaClassBase::safeMetaCast(v, dmc)) {\n"
        "\t\t\tOSData *d = static_cast<OSData *>(v);\n"
        "\t\t\tconst uint8_t *p = (const uint8_t *)d->getBytesNoCopy();\n"
        "\t\t\tunsigned int len = d->getLength();\n"
        "\t\t\tif (p != nullptr && len >= 4)\n"
        "\t\t\t\tval = (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);\n"
        "\t\t\telse if (p != nullptr && len >= 1)\n"
        "\t\t\t\tval = p[0];\n"
        "\t\t}\n"
        "\t\tv->release();\n"
        "\t}\n"
        "\to->release();\n"
        "\treturn val;\n"
        "}\n"
        "\n"
        "static bool\n"
        "xg_nvram_put_u32(const char *key, uint32_t val)\n"
        "{\n"
        "\tIORegistryEntry *o = IORegistryEntry::fromPath(\"/options\", gIODTPlane);\n"
        "\tuint8_t b[4] = { (uint8_t)val, (uint8_t)(val >> 8), (uint8_t)(val >> 16), (uint8_t)(val >> 24) };\n"
        "\tbool ok = false;\n"
        "\tif (o == nullptr)\n"
        "\t\treturn false;\n"
        "\tif (OSData *d = OSData::withBytes(b, sizeof(b))) {\n"
        "\t\tok = o->setProperty(key, d);\n"
        "\t\td->release();\n"
        "\t}\n"
        "\tif (IODTNVRAM *nv = OSDynamicCast(IODTNVRAM, o))\n"
        "\t\tnv->sync();\n"
        "\to->release();\n"
        "\treturn ok && xg_nvram_u32(key, 0xffffffffu) == val;\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_media_gate(void)\n"
        "{\n"
        "\tuint32_t g = xg_nvram_u32(\"xegfx-media-gt\", 0);\n"
        "\tgMediaGate = g;\n"
        "\tif (g == 1)\n"
        "\t\tgMediaOn = xg_nvram_put_u32(\"xegfx-media-gt\", 2);\n"
        "\telse if (g == 3)\n"
        "\t\tgMediaOn = true;\n"
        "\tif (gMediaOn && !xg_env_has(\"xegfx.media_gt=1\"))\n"
        "\t\tstrlcat(xg_env, \" xegfx.media_gt=1\", sizeof(xg_env));\n"
        "\tIOLog(\"XeGfx M1: media GT gate %u -> %s\\n\", g, gMediaOn ? \"on\" : \"off\");\n"
        "}\n"
        "\n"
    )
    anchor_kfn = "static int\nxg_run_stage(int s)\n"
    assert anchor_kfn in ktxt, f"Expected xg_run_stage definition not found in {kext_cpp}"
    ktxt = ktxt.replace(anchor_kfn, media_gate_impl + anchor_kfn, 1)
    kext_cpp.write_text(ktxt, encoding="utf-8")

    # 4. tools/link.sh: embed and package mtl_huc_gsc.bin + mtl_gsc_1.bin alongside mtl_guc_70.bin
    link_sh = wtl_dir / "tools" / "link.sh"
    ltxt = link_sh.read_text(encoding="utf-8")
    old_fws = 'FWS="mtl_guc_70.bin"\n'
    new_fws = 'FWS="mtl_guc_70.bin mtl_huc_gsc.bin mtl_gsc_1.bin"\n'
    assert old_fws in ltxt, f"Expected FWS line not found in {link_sh}"
    ltxt = ltxt.replace(old_fws, new_fws, 1)
    old_cp = '  cp "$FW/mtl_guc_70.bin" "$FW/LICENSE.i915" "$B/Resources/"\n'
    new_cp = (
        '  cp "$FW/mtl_guc_70.bin" "$FW/LICENSE.i915" "$B/Resources/"\n'
        '  for f in mtl_huc_gsc.bin mtl_gsc_1.bin; do [ -f "$FW/$f" ] && cp "$FW/$f" "$B/Resources/"; done\n'
    )
    assert old_cp in ltxt, f"Expected firmware copy line not found in {link_sh}"
    link_sh.write_text(ltxt.replace(old_cp, new_cp, 1), encoding="utf-8")

    # 5. xkpi/src/lkpi/linux_page.c: honor WC + initial cache flush in vmap() for Wa_22016122933
    lp_c = wtl_dir / "xkpi" / "src" / "lkpi" / "linux_page.c"
    ptxt = lp_c.read_text(encoding="utf-8")
    old_vmap = (
        "void *\n"
        "vmap(struct page **pages, unsigned int count, unsigned long flags, int prot)\n"
        "{\n"
        "\tunsigned long long *pa;\n"
        "\tunsigned int i;\n"
        "\tvoid *off;\n"
        "\n"
        "\tif (count == 0)\n"
        "\t\treturn (NULL);\n"
        "\tpa = malloc(count * sizeof(*pa), M_TEMP, M_WAITOK);\n"
        "\tfor (i = 0; i < count; i++)\n"
        "\t\tpa[i] = VM_PAGE_TO_PHYS(pages[i]);\n"
        "\t/* as pmap_qenter did: the pages' own memory attribute, not prot */\n"
        "\toff = xg_vm_vmap_pa(pa, count, pages[0]->md.pat_mode);\n"
        "\tfree(pa, M_TEMP);\n"
        "\tif (off != NULL)\n"
        "\t\tvmmap_add(off, ptoa(count));\n"
        "\treturn (off);\n"
        "}\n"
    )
    new_vmap = (
        "int xg_vmap_honor_wc;\n"
        "extern void xg_vm_x_flush(void *va, unsigned long long len);\n"
        "\n"
        "void *\n"
        "vmap(struct page **pages, unsigned int count, unsigned long flags, int prot)\n"
        "{\n"
        "\tunsigned long long *pa;\n"
        "\tunsigned int i;\n"
        "\tvoid *off;\n"
        "\tint ma = count != 0 ? pages[0]->md.pat_mode : VM_MEMATTR_DEFAULT;\n"
        "\n"
        "\tif (count == 0)\n"
        "\t\treturn (NULL);\n"
        "\tif (xg_vmap_honor_wc && pgprot2cachemode(prot) == VM_MEMATTR_WRITE_COMBINING)\n"
        "\t\tma = VM_MEMATTR_WRITE_COMBINING;\n"
        "\tpa = malloc(count * sizeof(*pa), M_TEMP, M_WAITOK);\n"
        "\tfor (i = 0; i < count; i++)\n"
        "\t\tpa[i] = VM_PAGE_TO_PHYS(pages[i]);\n"
        "\toff = xg_vm_vmap_pa(pa, count, ma);\n"
        "\tfree(pa, M_TEMP);\n"
        "\tif (off != NULL) {\n"
        "\t\tif (xg_vmap_honor_wc && ma == VM_MEMATTR_WRITE_COMBINING)\n"
        "\t\t\txg_vm_x_flush(off, ptoa(count));\n"
        "\t\tvmmap_add(off, ptoa(count));\n"
        "\t}\n"
        "\treturn (off);\n"
        "}\n"
    )
    assert old_vmap in ptxt, f"Expected vmap() body not found in {lp_c}"
    lp_c.write_text(ptxt.replace(old_vmap, new_vmap, 1), encoding="utf-8")

    # 6. drm-kmod drivers/gpu/drm/i915/gt/intel_gt.c: enable GT1 when xegfx.media_gt=1
    gt_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gt" / "intel_gt.c"
    gtxt = gt_c.read_text(encoding="utf-8")
    old_ginc = "#include <drm/drm_managed.h>\n"
    new_ginc = (
        "#include <drm/drm_managed.h>\n"
        "#ifdef __FreeBSD__\n"
        "#include <sys/kernel.h>\n"
        "extern int xg_vmap_honor_wc;\n"
        "#endif\n"
    )
    assert old_ginc in gtxt, f"Expected drm_managed.h include not found in {gt_c}"
    gtxt = gtxt.replace(old_ginc, new_ginc, 1)

    old_gt1 = (
        "\t\t\tif (!IS_ENABLED(CONFIG_INTEL_MEI_HDCP)) {\n"
        "\t\t\t\tdrm_info(&i915->drm,\n"
        '\t\t\t\t\t\t"Skipping GT1 (Standalone Media GT) - MEI driver not available on FreeBSD\\n");\n'
        "\t\t\t\tret = 0;\n"
        "\t\t\t\tcontinue;\n"
        "\t\t\t}\n"
    )
    new_gt1 = (
        "\t\t\tif (!IS_ENABLED(CONFIG_INTEL_MEI_HDCP)) {\n"
        "\t\t\t\tint xg_media_gt = 0;\n"
        '\t\t\t\tTUNABLE_INT_FETCH("xegfx.media_gt", &xg_media_gt);\n'
        "\t\t\t\tif (!xg_media_gt) {\n"
        "\t\t\t\t\tdrm_info(&i915->drm,\n"
        '\t\t\t\t\t\t\t"Skipping GT1 (Standalone Media GT) - MEI driver not available on FreeBSD\\n");\n'
        "\t\t\t\t\tret = 0;\n"
        "\t\t\t\t\tcontinue;\n"
        "\t\t\t\t}\n"
        "\t\t\t\txg_vmap_honor_wc = 1;\n"
        '\t\t\t\tdrm_info(&i915->drm, "XeGfx: setting up GT1 (Standalone Media GT) without MEI (xegfx.media_gt=1, vmap honours WC)\\n");\n'
        "\t\t\t}\n"
    )
    assert old_gt1 in gtxt, f"Expected GT1 MEI skip block not found in {gt_c}"
    gt_c.write_text(gtxt.replace(old_gt1, new_gt1, 1), encoding="utf-8")

    # 7. drm-kmod drivers/gpu/drm/i915/gt/uc/intel_guc_slpc.c: flush GT_MEDIA SLPC shared page after reset
    slpc_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gt" / "uc" / "intel_guc_slpc.c"
    stxt = slpc_c.read_text(encoding="utf-8")
    old_slpc = "\tslpc_shared_data_reset(slpc);\n"
    new_slpc = (
        "\tslpc_shared_data_reset(slpc);\n"
        "\tif (slpc_to_gt(slpc)->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(slpc->vaddr, slpc->vma->size);\n"
        "\t\twmb();\n"
        "\t}\n"
    )
    assert old_slpc in stxt, f"Expected slpc_shared_data_reset(slpc) anchor not found in {slpc_c}"
    slpc_c.write_text(stxt.replace(old_slpc, new_slpc, 1), encoding="utf-8")

    # 8. shim/src/xnu/xg_vm.cpp: real x86_64 clflush+mfence in xg_vm_x_flush()
    #    On x86_64 macOS XNU, IOFlushProcessorCache() is a no-op, leaving stale WB shmem lines
    #    that corrupt non-snooped GT1 GuC ADS/CT reads (UKernel=0x74 illegal save/restore reg).
    vm_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_vm.cpp"
    vtxt = vm_cpp.read_text(encoding="utf-8")
    old_flush = (
        'extern "C" void\n'
        "xg_vm_x_flush(void *va, unsigned long long len)\n"
        "{\n"
        "\tIOFlushProcessorCache(kernel_task, (IOVirtualAddress)va, (IOByteCount)len);\n"
        "}\n"
    )
    new_flush = (
        'extern "C" void\n'
        "xg_vm_x_flush(void *va, unsigned long long len)\n"
        "{\n"
        "#if defined(__x86_64__)\n"
        "\tif (va != nullptr && len != 0) {\n"
        "\t\tuintptr_t a = (uintptr_t)va & ~63ull;\n"
        "\t\tuintptr_t e = (uintptr_t)va + (uintptr_t)len;\n"
        '\t\t__asm__ __volatile__("mfence" ::: "memory");\n'
        "\t\tfor (; a < e; a += 64)\n"
        '\t\t\t__asm__ __volatile__("clflush (%0)" :: "r"(a) : "memory");\n'
        '\t\t__asm__ __volatile__("mfence" ::: "memory");\n'
        "\t}\n"
        "#else\n"
        "\tIOFlushProcessorCache(kernel_task, (IOVirtualAddress)va, (IOByteCount)len);\n"
        "#endif\n"
        "}\n"
    )
    assert old_flush in vtxt, f"Expected xg_vm_x_flush body not found in {vm_cpp}"
    vm_cpp.write_text(vtxt.replace(old_flush, new_flush, 1), encoding="utf-8")

    # 9. drm-kmod drivers/gpu/drm/i915/gt/uc/intel_guc_ads.c: flush GT_MEDIA ADS after init, late init, and private reset
    ads_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gt" / "uc" / "intel_guc_ads.c"
    atxt = ads_c.read_text(encoding="utf-8")
    old_ainc = "#include <linux/bsearch.h>\n"
    new_ainc = "#include <drm/drm_cache.h>\n#include <linux/bsearch.h>\n"
    assert old_ainc in atxt, f"Expected bsearch.h include not found in {ads_c}"
    atxt = atxt.replace(old_ainc, new_ainc, 1)
    old_aflush = "\ti915_gem_object_flush_map(guc->ads_vma->obj);\n}\n"
    new_aflush = (
        "\ti915_gem_object_flush_map(guc->ads_vma->obj);\n"
        "\tif (gt->type == GT_MEDIA && !guc->ads_map.is_iomem && guc->ads_map.vaddr) {\n"
        "\t\tdrm_clflush_virt_range(guc->ads_map.vaddr, guc->ads_vma->size);\n"
        "\t\twmb();\n"
        "\t}\n"
        "}\n"
    )
    assert old_aflush in atxt, f"Expected __guc_ads_init flush tail not found in {ads_c}"
    atxt = atxt.replace(old_aflush, new_aflush, 1)
    old_alate = "\tguc_init_golden_context(guc);\n}\n"
    new_alate = (
        "\tguc_init_golden_context(guc);\n"
        "\tif (guc_to_gt(guc)->type == GT_MEDIA && !guc->ads_map.is_iomem && guc->ads_map.vaddr) {\n"
        "\t\tdrm_clflush_virt_range(guc->ads_map.vaddr, guc->ads_vma->size);\n"
        "\t\twmb();\n"
        "\t}\n"
        "}\n"
    )
    assert old_alate in atxt, f"Expected intel_guc_ads_init_late tail not found in {ads_c}"
    atxt = atxt.replace(old_alate, new_alate, 1)
    old_apriv = (
        "\tiosys_map_memset(&guc->ads_map, guc_ads_private_data_offset(guc),\n"
        "\t\t\t 0, size);\n"
        "}\n"
    )
    new_apriv = (
        "\tiosys_map_memset(&guc->ads_map, guc_ads_private_data_offset(guc),\n"
        "\t\t\t 0, size);\n"
        "\tif (guc_to_gt(guc)->type == GT_MEDIA && !guc->ads_map.is_iomem && guc->ads_map.vaddr) {\n"
        "\t\tdrm_clflush_virt_range((char *)guc->ads_map.vaddr + guc_ads_private_data_offset(guc), size);\n"
        "\t\twmb();\n"
        "\t}\n"
        "}\n"
    )
    assert old_apriv in atxt, f"Expected guc_ads_private_data_reset tail not found in {ads_c}"
    ads_c.write_text(atxt.replace(old_apriv, new_apriv, 1), encoding="utf-8")

    # 10. shim/src/fbsd/xg_vm.c + drm-kmod i915_gem_shmem.c:
    #     On Tahoe XNU, single contiguous physical runs (nr == 1) unconditionally force WC PTEs
    #     (VM_WIMG_WCOMB = 0x6 -> INTEL_PTE_PAT|INTEL_PTE_NCACHE) in _vm_fault$XNU_INTERNAL, whereas
    #     disjoint runs (nr > 1) stay WB-cached and break non-snooping GT1 GuC CT (ct->vma = 6 pp,
    #     ETIMEDOUT -60). Preallocate 2..32-page empty shmem objects as single contiguous runs when
    #     xg_vmap_honor_wc is active, with adaptive backoff (floor 8 pp on slow scan + retry <= 8 pp).
    vm_c = wtl_dir / "shim" / "src" / "fbsd" / "xg_vm.c"
    vmctxt = vm_c.read_text(encoding="utf-8")
    old_vm_anchor = "/* swap objects have no backing store here, so a missing page is a zero-filled one (vm_page_zero_invalid) */\n"
    contig_impl = (
        "/* XeGfx M1 + Fromnowon 0035: bounded contiguous prealloc (2..32 pp) with adaptive backoff for GT1 WC */\n"
        "extern uint64_t mach_absolute_time(void);\n"
        "extern void absolutetime_to_nanoseconds(uint64_t abstime, uint64_t *result);\n"
        "static int xg_vm_contig_cap = 32;\n"
        "static uint64_t xg_vm_contig_backoff_ts;\n"
        "#define XG_VM_CONTIG_MAX_PP  32\n"
        "#define XG_VM_CONTIG_SLOW_NS 150000000ull\n"
        "#define XG_VM_CONTIG_COOL_NS 60000000000ull\n"
        "\n"
        "static int\n"
        "xg_vm_contig_cap_get(void)\n"
        "{\n"
        "\tint eff = __atomic_load_n(&xg_vm_contig_cap, __ATOMIC_ACQUIRE);\n"
        "\tif (eff < XG_VM_CONTIG_MAX_PP) {\n"
        "\t\tuint64_t ts = __atomic_load_n(&xg_vm_contig_backoff_ts, __ATOMIC_ACQUIRE);\n"
        "\t\tif (ts != 0) {\n"
        "\t\t\tuint64_t now = mach_absolute_time(), elapsed_ns = 0;\n"
        "\t\t\tif (now > ts)\n"
        "\t\t\t\tabsolutetime_to_nanoseconds(now - ts, &elapsed_ns);\n"
        "\t\t\tif (elapsed_ns >= XG_VM_CONTIG_COOL_NS &&\n"
        "\t\t\t    __atomic_compare_exchange_n(&xg_vm_contig_backoff_ts, &ts, now, 0,\n"
        "\t\t\t    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {\n"
        "\t\t\t\tint next = (eff < 2) ? 2 : (eff << 1);\n"
        "\t\t\t\tif (next > XG_VM_CONTIG_MAX_PP)\n"
        "\t\t\t\t\tnext = XG_VM_CONTIG_MAX_PP;\n"
        "\t\t\t\t__atomic_store_n(&xg_vm_contig_cap, next, __ATOMIC_RELEASE);\n"
        "\t\t\t\treturn (next);\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "\treturn (eff);\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_vm_contig_cap_backoff(u_long failed_chunk, bool is_slow)\n"
        "{\n"
        "\tint target = (failed_chunk >= 4) ? (int)(failed_chunk >> 1) : (is_slow ? 2 : 0);\n"
        "\tif (is_slow && target < 8)\n"
        "\t\ttarget = 8;\n"
        "\tint cur = __atomic_load_n(&xg_vm_contig_cap, __ATOMIC_ACQUIRE);\n"
        "\t__atomic_store_n(&xg_vm_contig_backoff_ts, mach_absolute_time(), __ATOMIC_RELEASE);\n"
        "\twhile (cur > target) {\n"
        "\t\tif (__atomic_compare_exchange_n(&xg_vm_contig_cap, &cur, target, 0,\n"
        "\t\t    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED))\n"
        "\t\t\tbreak;\n"
        "\t}\n"
        "}\n"
        "\n"
        "void\n"
        "xg_vm_shmem_prealloc_contig(vm_object_t object, unsigned long npages)\n"
        "{\n"
        "\tstruct pctrie_iter pages;\n"
        "\tstruct xg_vm_run *cr;\n"
        "\tuint64_t t0, t1, elapsed_ns = 0;\n"
        "\tunsigned long i, inserted = 0;\n"
        "\tint cap;\n"
        "\n"
        "\tif (object == NULL || npages < 2 || object->memattr != VM_MEMATTR_DEFAULT)\n"
        "\t\treturn;\n"
        "\tcap = xg_vm_contig_cap_get();\n"
        "\tif (cap < 2 || npages > (unsigned long)cap)\n"
        "\t\treturn;\n"
        "\tVM_OBJECT_WLOCK(object);\n"
        "\tif (object->resident_page_count != 0) {\n"
        "\t\tVM_OBJECT_WUNLOCK(object);\n"
        "\t\treturn;\n"
        "\t}\n"
        "\tVM_OBJECT_WUNLOCK(object);\n"
        "\n"
        "\tt0 = mach_absolute_time();\n"
        "\tcr = xg_vm_run_alloc(npages, 0, ~(vm_paddr_t)0, PAGE_SIZE, 0, VM_MEMATTR_DEFAULT, XG_RUN_PAGES, NULL);\n"
        "\tif (cr == NULL && npages <= 8)\n"
        "\t\tcr = xg_vm_run_alloc(npages, 0, ~(vm_paddr_t)0, PAGE_SIZE, 0, VM_MEMATTR_DEFAULT, XG_RUN_PAGES, NULL);\n"
        "\tt1 = mach_absolute_time();\n"
        "\tif (t1 > t0)\n"
        "\t\tabsolutetime_to_nanoseconds(t1 - t0, &elapsed_ns);\n"
        "\tif (cr == NULL) {\n"
        "\t\txg_vm_contig_cap_backoff(npages, false);\n"
        "\t\treturn;\n"
        "\t}\n"
        "\tif (elapsed_ns >= XG_VM_CONTIG_SLOW_NS)\n"
        "\t\txg_vm_contig_cap_backoff(npages, true);\n"
        "\n"
        "\tif (cr->kva != NULL)\n"
        "\t\tmemset(cr->kva, 0, ptoa(npages));\n"
        "\telse\n"
        "\t\tfor (i = 0; i < npages; i++)\n"
        "\t\t\txg_vm_zero(&cr->pages[i]);\n"
        "\tfor (i = 0; i < npages; i++) {\n"
        "\t\tcr->pages[i].flags |= PG_ZERO;\n"
        "\t\tcr->pages[i].valid = VM_PAGE_BITS_ALL;\n"
        "\t}\n"
        "\n"
        "\tVM_OBJECT_WLOCK(object);\n"
        "\tif (object->resident_page_count == 0) {\n"
        "\t\tvm_page_iter_init(&pages, object);\n"
        "\t\tfor (i = 0; i < npages; i++) {\n"
        "\t\t\tvm_page_t m = &cr->pages[i];\n"
        "\t\t\tm->busy_lock = VPB_CURTHREAD_EXCLUSIVE;\n"
        "\t\t\tif (vm_page_iter_insert(m, object, (vm_pindex_t)i, &pages) != 0) {\n"
        "\t\t\t\tm->busy_lock = VPB_UNBUSIED;\n"
        "\t\t\t\tbreak;\n"
        "\t\t\t}\n"
        "\t\t\tatomic_store_rel_int(&m->busy_lock, VPB_UNBUSIED);\n"
        "\t\t\tinserted++;\n"
        "\t\t}\n"
        "\t}\n"
        "\tVM_OBJECT_WUNLOCK(object);\n"
        "\tfor (i = inserted; i < npages; i++)\n"
        "\t\txg_vm_page_release(&cr->pages[i]);\n"
        "}\n"
        "\n"
    )
    assert old_vm_anchor in vmctxt, f"Expected vm_page_grab_valid comment anchor not found in {vm_c}"
    vm_c.write_text(vmctxt.replace(old_vm_anchor, contig_impl + old_vm_anchor, 1), encoding="utf-8")

    shm_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gem" / "i915_gem_shmem.c"
    shmtxt = shm_c.read_text(encoding="utf-8")
    old_shm_inc = '#include "i915_drv.h"\n'
    new_shm_inc = (
        '#include "i915_drv.h"\n'
        "#ifdef __FreeBSD__\n"
        "extern int xg_vmap_honor_wc;\n"
        "extern void xg_vm_shmem_prealloc_contig(vm_object_t object, unsigned long npages);\n"
        "#endif\n"
    )
    assert old_shm_inc in shmtxt, f"Expected i915_drv.h include not found in {shm_c}"
    shmtxt = shmtxt.replace(old_shm_inc, new_shm_inc, 1)
    old_shm_loop = "\tsg = st->sgl;\n\tst->nents = 0;\n\tfor (i = 0; i < page_count; i++) {\n"
    new_shm_loop = (
        "#ifdef __FreeBSD__\n"
        "\tif (xg_vmap_honor_wc && page_count >= 2 && page_count <= 32)\n"
        "\t\txg_vm_shmem_prealloc_contig(mapping, page_count);\n"
        "#endif\n"
        "\tsg = st->sgl;\n"
        "\tst->nents = 0;\n"
        "\tfor (i = 0; i < page_count; i++) {\n"
    )
    assert old_shm_loop in shmtxt, f"Expected shmem_sg_alloc_table loop anchor not found in {shm_c}"
    shm_c.write_text(shmtxt.replace(old_shm_loop, new_shm_loop, 1), encoding="utf-8")

    # 11. drm-kmod drivers/gpu/drm/i915/gt/uc/intel_guc_ct.c: explicit clflush on GT_MEDIA CTB
    #     Guarantees CPU<->GuC coherence even if ct->vma falls back to non-contiguous WB pages.
    ct_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gt" / "uc" / "intel_guc_ct.c"
    cttxt = ct_c.read_text(encoding="utf-8")
    old_ctinc = '#include "i915_drv.h"\n'
    new_ctinc = '#include <drm/drm_cache.h>\n#include "i915_drv.h"\n'
    assert old_ctinc in cttxt, f"Expected i915_drv.h include not found in {ct_c}"
    cttxt = cttxt.replace(old_ctinc, new_ctinc, 1)

    old_ctw = (
        "\t/* now update descriptor */\n"
        "\tWRITE_ONCE(desc->tail, tail);\n"
    )
    new_ctw = (
        "\tif (guc_to_gt(ct_to_guc(ct))->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(cmds, size * sizeof(u32));\n"
        "\t\twmb();\n"
        "\t}\n"
        "\n"
        "\t/* now update descriptor */\n"
        "\tWRITE_ONCE(desc->tail, tail);\n"
        "\tif (guc_to_gt(ct_to_guc(ct))->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(desc, sizeof(*desc));\n"
        "\t\twmb();\n"
        "\t}\n"
    )
    assert old_ctw in cttxt, f"Expected ct_write desc->tail anchor not found in {ct_c}"
    cttxt = cttxt.replace(old_ctw, new_ctw, 1)

    old_ctroom = (
        "\tif (atomic_read(&ctb->space) >= len_dw)\n"
        "\t\treturn true;\n"
        "\n"
        "\thead = READ_ONCE(desc->head);\n"
    )
    new_ctroom = (
        "\tif (atomic_read(&ctb->space) >= len_dw)\n"
        "\t\treturn true;\n"
        "\n"
        "\tif (guc_to_gt(ct_to_guc(ct))->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(desc, sizeof(*desc));\n"
        "\t\tmb();\n"
        "\t}\n"
        "\thead = READ_ONCE(desc->head);\n"
    )
    assert old_ctroom in cttxt, f"Expected h2g_has_room anchor not found in {ct_c}"
    cttxt = cttxt.replace(old_ctroom, new_ctroom, 1)

    old_ctr_head = (
        "\tu32 head = ctb->head;\n"
        "\tu32 tail = READ_ONCE(desc->tail);\n"
        "\tu32 size = ctb->size;\n"
        "\tu32 *cmds = ctb->cmds;\n"
        "\ts32 available;\n"
        "\tunsigned int len;\n"
        "\tunsigned int i;\n"
        "\tu32 header;\n"
    )
    new_ctr_head = (
        "\tu32 head = ctb->head;\n"
        "\tu32 tail;\n"
        "\tu32 size = ctb->size;\n"
        "\tu32 *cmds = ctb->cmds;\n"
        "\ts32 available;\n"
        "\tunsigned int len;\n"
        "\tunsigned int i;\n"
        "\tu32 header;\n"
        "\n"
        "\tif (guc_to_gt(ct_to_guc(ct))->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(desc, sizeof(*desc));\n"
        "\t\tmb();\n"
        "\t}\n"
        "\ttail = READ_ONCE(desc->tail);\n"
    )
    assert old_ctr_head in cttxt, f"Expected ct_read header decl anchor not found in {ct_c}"
    cttxt = cttxt.replace(old_ctr_head, new_ctr_head, 1)

    old_ctr_cmds = "\theader = cmds[head];\n"
    new_ctr_cmds = (
        "\tif (guc_to_gt(ct_to_guc(ct))->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(cmds, size * sizeof(u32));\n"
        "\t\trmb();\n"
        "\t}\n"
        "\theader = cmds[head];\n"
    )
    assert old_ctr_cmds in cttxt, f"Expected ct_read cmds[head] anchor not found in {ct_c}"
    cttxt = cttxt.replace(old_ctr_cmds, new_ctr_cmds, 1)

    old_ctr_tail = (
        "\t/* now update descriptor */\n"
        "\tWRITE_ONCE(desc->head, head);\n"
    )
    new_ctr_tail = (
        "\t/* now update descriptor */\n"
        "\tWRITE_ONCE(desc->head, head);\n"
        "\tif (guc_to_gt(ct_to_guc(ct))->type == GT_MEDIA) {\n"
        "\t\tdrm_clflush_virt_range(desc, sizeof(*desc));\n"
        "\t\twmb();\n"
        "\t}\n"
    )
    assert old_ctr_tail in cttxt, f"Expected ct_read desc->head anchor not found in {ct_c}"
    ct_c.write_text(cttxt.replace(old_ctr_tail, new_ctr_tail, 1), encoding="utf-8")

    # 12. drm-kmod drivers/gpu/drm/i915/i915_gem.c: isolate GT1 (GT_MEDIA) init failures so GT0 desktop never wedges
    gem_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "i915_gem.c"
    gemtxt = gem_c.read_text(encoding="utf-8")
    old_gem_loop = (
        "\tfor_each_gt(gt, dev_priv, i) {\n"
        "\t\tret = intel_gt_init(gt);\n"
        "\t\tif (ret)\n"
        "\t\t\tgoto err_unlock;\n"
        "\t}\n"
    )
    new_gem_loop = (
        "\tfor_each_gt(gt, dev_priv, i) {\n"
        "\t\tret = intel_gt_init(gt);\n"
        "\t\tif (ret) {\n"
        "#ifdef __FreeBSD__\n"
        "\t\t\tif (gt->type == GT_MEDIA) {\n"
        "\t\t\t\tdrm_warn(&dev_priv->drm,\n"
        '\t\t\t\t\t "XeGfx: GT1 (Media GT) init failed (%d) -- isolating GT1, keeping GT0 desktop active\\n",\n'
        "\t\t\t\t\t ret);\n"
        "\t\t\t\tintel_uc_cleanup_firmwares(&gt->uc);\n"
        "\t\t\t\tdev_priv->gt[i] = NULL;\n"
        "\t\t\t\tret = 0;\n"
        "\t\t\t\tcontinue;\n"
        "\t\t\t}\n"
        "#endif\n"
        "\t\t\tgoto err_unlock;\n"
        "\t\t}\n"
        "\t}\n"
    )
    assert old_gem_loop in gemtxt, f"Expected intel_gt_init loop anchor not found in {gem_c}"
    gem_c.write_text(gemtxt.replace(old_gem_loop, new_gem_loop, 1), encoding="utf-8")

    print("Applied Fromnowon 0030+0035 Media GT1 (xegfx-media-gt fuse, HuC/GSC FW, 2..32pp contig WC prealloc, ADS/SLPC/CTB clflush, non-fatal GT1 isolation).", flush=True)


def patch_shmem_multipage_and_lowmem(wtl_dir: Path, drm_dir: Path):
    """Add multi-page contiguous shmem allocation (2M->512K->64K->16K->4K with adaptive backoff)
    and watermark-triggered vm_lowmem shrinker (debug.xegfx_shmem, debug.xegfx_shmem_contig,
    debug.xegfx_lowmem_mb). Cuts per-page IOBufferMemoryDescriptor / XNU Wired metadata 16x-512x
    with zero new undefined kernel KPI symbols."""
    # 1. shim/src/fbsd/xg_vm.c: multi-page shmem batch + adaptive backoff + async vm_lowmem kick
    vm_c = wtl_dir / "shim" / "src" / "fbsd" / "xg_vm.c"
    vtxt = vm_c.read_text(encoding="utf-8")

    old_inc = "#include <sys/fbio.h>\n"
    new_inc = (
        "#include <sys/fbio.h>\n"
        "#include <sys/eventhandler.h>\n"
        "extern uint64_t mach_absolute_time(void);\n"
        "extern void absolutetime_to_nanoseconds(uint64_t abstime, uint64_t *result);\n"
        "extern void xg_kext_kick_lowmem(void);\n"
    )
    assert old_inc in vtxt, f"Expected sys/fbio.h include not found in {vm_c}"
    vtxt = vtxt.replace(old_inc, new_inc, 1)

    old_np = "static volatile u_long xg_vm_npages;\t/* pages the shim holds, for vm_free_count */\n"
    new_np = (
        "volatile u_long xg_vm_npages;\t/* pages the shim holds, for vm_free_count */\n"
        "\n"
        "/* Multi-page contiguous shmem allocation with adaptive backoff (default 16=64K; opt-in 128/512) */\n"
        "int xg_vm_shmem_batch_on = 1;\n"
        "int xg_vm_shmem_contig = 16;\n"
        "int xg_vm_shmem_contig_eff = 16;\n"
        "static int xg_vm_shmem_contig_last_cfg = 16;\n"
        "static uint64_t xg_vm_sb_contig_backoff_ts;\n"
        "#define\tXG_VM_SB_SLOW_NS\t50000000ull\t/* 50 ms slow contiguous scan triggers backoff */\n"
        "#define\tXG_VM_SB_COOL_NS\t60000000000ull\t/* 60 s cooldown before stepping back up */\n"
        "static const u_long xg_vm_sb_ladder[4] = { 512, 128, 16, 4 };\n"
        "volatile unsigned long long xg_vm_sb_calls, xg_vm_sb_pages, xg_vm_sb_existing_pages;\n"
        "volatile unsigned long long xg_vm_sb_contig_runs, xg_vm_sb_contig_pages;\n"
        "volatile unsigned long long xg_vm_sb_contig_fallbacks, xg_vm_sb_contig_backoffs, xg_vm_sb_contig_slow;\n"
        "volatile unsigned long long xg_vm_sb_tier_runs[5];\t/* 0:2M, 1:512K, 2:64K, 3:16K, 4:4K */\n"
        "volatile unsigned long long xg_vm_sb_tier_pages[5];\n"
        "\n"
        "/* Watermark-triggered vm_lowmem -> linuxkpi shrinkers (i915_gem_shrink / ttm_pool_shrink) */\n"
        "int xg_vm_lowmem_mb = 2048;\t/* default 2048 MiB (524288 pages); 0 = disabled */\n"
        "#define\tXG_VM_LOWMEM_COOL_NS\t5000000000ull\t/* 5 s minimum interval between shrinker kicks */\n"
        "static volatile int xg_vm_lowmem_armed;\n"
        "static uint64_t xg_vm_lowmem_ts;\n"
        "volatile unsigned long long xg_vm_lowmem_kicks, xg_vm_lowmem_runs, xg_vm_lowmem_freed_pages;\n"
        "\n"
        "static int\n"
        "xg_vm_sb_ladder_step_down(u_long chunk)\n"
        "{\n"
        "\tif (chunk > 128)\n"
        "\t\treturn (128);\n"
        "\tif (chunk > 16)\n"
        "\t\treturn (16);\n"
        "\tif (chunk > 4)\n"
        "\t\treturn (4);\n"
        "\treturn (0);\n"
        "}\n"
        "\n"
        "static int\n"
        "xg_vm_sb_ladder_step_up(int eff, int cfg)\n"
        "{\n"
        "\tint next;\n"
        "\n"
        "\tif (eff < 4)\n"
        "\t\tnext = 4;\n"
        "\telse if (eff < 16)\n"
        "\t\tnext = 16;\n"
        "\telse if (eff < 128)\n"
        "\t\tnext = 128;\n"
        "\telse\n"
        "\t\tnext = 512;\n"
        "\treturn (next > cfg ? cfg : next);\n"
        "}\n"
        "\n"
        "static int\n"
        "xg_vm_sb_tier_index(u_long npages)\n"
        "{\n"
        "\tif (npages >= 512)\n"
        "\t\treturn (0);\n"
        "\tif (npages >= 128)\n"
        "\t\treturn (1);\n"
        "\tif (npages >= 16)\n"
        "\t\treturn (2);\n"
        "\tif (npages >= 4)\n"
        "\t\treturn (3);\n"
        "\treturn (4);\n"
        "}\n"
        "\n"
        "static int\n"
        "xg_vm_sb_contig_cap_get(int cfg)\n"
        "{\n"
        "\tint eff, last_cfg;\n"
        "\tuint64_t now, ts, elapsed_ns;\n"
        "\n"
        "\tif (cfg < 4)\n"
        "\t\treturn (0);\n"
        "\tif (cfg > 512)\n"
        "\t\tcfg = 512;\n"
        "\tlast_cfg = __atomic_load_n(&xg_vm_shmem_contig_last_cfg, __ATOMIC_RELAXED);\n"
        "\tif (cfg != last_cfg) {\n"
        "\t\tif (__atomic_compare_exchange_n(&xg_vm_shmem_contig_last_cfg, &last_cfg, cfg, 0,\n"
        "\t\t    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {\n"
        "\t\t\t__atomic_store_n(&xg_vm_shmem_contig_eff, cfg, __ATOMIC_RELEASE);\n"
        "\t\t\t__atomic_store_n(&xg_vm_sb_contig_backoff_ts, 0ull, __ATOMIC_RELEASE);\n"
        "\t\t}\n"
        "\t\treturn (cfg);\n"
        "\t}\n"
        "\teff = __atomic_load_n(&xg_vm_shmem_contig_eff, __ATOMIC_ACQUIRE);\n"
        "\tif (eff > cfg) {\n"
        "\t\t__atomic_store_n(&xg_vm_shmem_contig_eff, cfg, __ATOMIC_RELEASE);\n"
        "\t\treturn (cfg);\n"
        "\t}\n"
        "\tif (eff < cfg) {\n"
        "\t\tts = __atomic_load_n(&xg_vm_sb_contig_backoff_ts, __ATOMIC_ACQUIRE);\n"
        "\t\tif (ts != 0) {\n"
        "\t\t\tnow = mach_absolute_time();\n"
        "\t\t\telapsed_ns = 0;\n"
        "\t\t\tif (now > ts)\n"
        "\t\t\t\tabsolutetime_to_nanoseconds(now - ts, &elapsed_ns);\n"
        "\t\t\tif (elapsed_ns >= XG_VM_SB_COOL_NS) {\n"
        "\t\t\t\tif (__atomic_compare_exchange_n(&xg_vm_sb_contig_backoff_ts, &ts, now, 0,\n"
        "\t\t\t\t    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {\n"
        "\t\t\t\t\tint next_eff = xg_vm_sb_ladder_step_up(eff, cfg);\n"
        "\t\t\t\t\t__atomic_store_n(&xg_vm_shmem_contig_eff, next_eff, __ATOMIC_RELEASE);\n"
        "\t\t\t\t\treturn (next_eff);\n"
        "\t\t\t\t}\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "\treturn (eff);\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_vm_sb_contig_cap_backoff(u_long failed_chunk, bool is_slow)\n"
        "{\n"
        "\tint target = xg_vm_sb_ladder_step_down(failed_chunk);\n"
        "\tint cur;\n"
        "\tuint64_t now;\n"
        "\n"
        "\tif (is_slow && target < 4)\n"
        "\t\ttarget = 4;\n"
        "\tcur = __atomic_load_n(&xg_vm_shmem_contig_eff, __ATOMIC_ACQUIRE);\n"
        "\tnow = mach_absolute_time();\n"
        "\t__atomic_store_n(&xg_vm_sb_contig_backoff_ts, now, __ATOMIC_RELEASE);\n"
        "\twhile (cur > target) {\n"
        "\t\tif (__atomic_compare_exchange_n(&xg_vm_shmem_contig_eff, &cur, target, 0,\n"
        "\t\t    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED))\n"
        "\t\t\tbreak;\n"
        "\t}\n"
        "\t__atomic_fetch_add(&xg_vm_sb_contig_backoffs, 1, __ATOMIC_RELAXED);\n"
        "\tif (is_slow)\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_contig_slow, 1, __ATOMIC_RELAXED);\n"
        "}\n"
        "\n"
        "static void\n"
        "xg_vm_lowmem_maybe_kick(void)\n"
        "{\n"
        "\tint mb = __atomic_load_n(&xg_vm_lowmem_mb, __ATOMIC_RELAXED);\n"
        "\tu_long thresh, cur;\n"
        "\tuint64_t now, ts, elapsed_ns;\n"
        "\tint zero = 0;\n"
        "\n"
        "\tif (mb <= 0)\n"
        "\t\treturn;\n"
        "\tthresh = ((u_long)mb) << 8;\n"
        "\tcur = __atomic_load_n(&xg_vm_npages, __ATOMIC_RELAXED);\n"
        "\tif (cur < thresh)\n"
        "\t\treturn;\n"
        "\tif (__atomic_load_n(&xg_vm_lowmem_armed, __ATOMIC_ACQUIRE) != 0)\n"
        "\t\treturn;\n"
        "\tnow = mach_absolute_time();\n"
        "\tts = __atomic_load_n(&xg_vm_lowmem_ts, __ATOMIC_ACQUIRE);\n"
        "\tif (ts != 0) {\n"
        "\t\tif (now <= ts)\n"
        "\t\t\treturn;\n"
        "\t\telapsed_ns = 0;\n"
        "\t\tabsolutetime_to_nanoseconds(now - ts, &elapsed_ns);\n"
        "\t\tif (elapsed_ns < XG_VM_LOWMEM_COOL_NS)\n"
        "\t\t\treturn;\n"
        "\t}\n"
        "\tif (!__atomic_compare_exchange_n(&xg_vm_lowmem_armed, &zero, 1, 0,\n"
        "\t    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED))\n"
        "\t\treturn;\n"
        "\t__atomic_store_n(&xg_vm_lowmem_ts, now, __ATOMIC_RELEASE);\n"
        "\t__atomic_fetch_add(&xg_vm_lowmem_kicks, 1, __ATOMIC_RELAXED);\n"
        "\txg_kext_kick_lowmem();\n"
        "}\n"
        "\n"
        "void\n"
        "xg_vm_lowmem_disarm(void)\n"
        "{\n"
        "\t__atomic_store_n(&xg_vm_lowmem_armed, 0, __ATOMIC_RELEASE);\n"
        "}\n"
        "\n"
        "void\n"
        "xg_vm_lowmem_run(void)\n"
        "{\n"
        "\tu_long before = __atomic_load_n(&xg_vm_npages, __ATOMIC_RELAXED);\n"
        "\tu_long after;\n"
        "\n"
        "\tEVENTHANDLER_INVOKE(vm_lowmem, 0);\n"
        "\tafter = __atomic_load_n(&xg_vm_npages, __ATOMIC_RELAXED);\n"
        "\tif (before > after)\n"
        "\t\t__atomic_fetch_add(&xg_vm_lowmem_freed_pages, before - after, __ATOMIC_RELAXED);\n"
        "\t__atomic_fetch_add(&xg_vm_lowmem_runs, 1, __ATOMIC_RELAXED);\n"
        "\t__atomic_store_n(&xg_vm_lowmem_armed, 0, __ATOMIC_RELEASE);\n"
        "}\n"
    )
    assert old_np in vtxt, f"Expected xg_vm_npages declaration not found in {vm_c}"
    vtxt = vtxt.replace(old_np, new_np, 1)

    old_add_np = "\tatomic_add_long(&xg_vm_npages, npages);\n"
    new_add_np = (
        "\tatomic_add_long(&xg_vm_npages, npages);\n"
        "\txg_vm_lowmem_maybe_kick();\n"
    )
    assert old_add_np in vtxt, f"Expected atomic_add_long(&xg_vm_npages) not found in {vm_c}"
    vtxt = vtxt.replace(old_add_np, new_add_np, 1)

    old_grab = "/* swap objects have no backing store here, so a missing page is a zero-filled one (vm_page_zero_invalid) */\n"
    batch_fn = (
        "void\n"
        "xg_vm_shmem_note_4k(void)\n"
        "{\n"
        "\t__atomic_fetch_add(&xg_vm_sb_tier_runs[4], 1, __ATOMIC_RELAXED);\n"
        "\t__atomic_fetch_add(&xg_vm_sb_tier_pages[4], 1, __ATOMIC_RELAXED);\n"
        "}\n"
        "\n"
        "u_long\n"
        "xg_vm_shmem_batch(vm_object_t object, vm_pindex_t start, u_long count, vm_page_t *out, u_long out_cap)\n"
        "{\n"
        "\tstruct pctrie_iter pages;\n"
        "\tstruct xg_vm_run *cr = NULL;\n"
        "\tu_long filled = 0, existing = 0, hole = 0, hole_start = 0;\n"
        "\tu_long chunk = 0, used_c = 0, i;\n"
        "\tbool stop = false;\n"
        "\tint max_c, cfg, ti;\n"
        "\n"
        "\tif (!__atomic_load_n(&xg_vm_shmem_batch_on, __ATOMIC_RELAXED) || object == NULL ||\n"
        "\t    count == 0 || out == NULL || out_cap == 0 || object->memattr != VM_MEMATTR_DEFAULT)\n"
        "\t\treturn (0);\n"
        "\txg_vm_init();\n"
        "\t__atomic_fetch_add(&xg_vm_sb_calls, 1, __ATOMIC_RELAXED);\n"
        "\n"
        "\tcfg = __atomic_load_n(&xg_vm_shmem_contig, __ATOMIC_RELAXED);\n"
        "\tmax_c = xg_vm_sb_contig_cap_get(cfg);\n"
        "\n"
        "\tVM_OBJECT_WLOCK(object);\n"
        "\tvm_page_iter_init(&pages, object);\n"
        "\twhile (filled < count && filled < out_cap) {\n"
        "\t\tvm_pindex_t pindex = (vm_pindex_t)(start + filled);\n"
        "\t\tvm_page_t m = vm_radix_iter_lookup(&pages, pindex);\n"
        "\n"
        "\t\tif (m != NULL) {\n"
        "\t\t\tif (m->busy_lock == VPB_UNBUSIED && vm_page_all_valid(m)) {\n"
        "\t\t\t\txg_vm_wire(m);\n"
        "\t\t\t\tout[filled++] = m;\n"
        "\t\t\t\texisting++;\n"
        "\t\t\t\tcontinue;\n"
        "\t\t\t}\n"
        "\t\t\tstop = true;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\t\tif (filled > 0)\n"
        "\t\t\tbreak;\n"
        "\t\tif (max_c >= 4) {\n"
        "\t\t\tu_long scan_lim = count;\n"
        "\t\t\tif (scan_lim > (u_long)max_c)\n"
        "\t\t\t\tscan_lim = (u_long)max_c;\n"
        "\t\t\thole_start = (u_long)start;\n"
        "\t\t\thole = 1;\n"
        "\t\t\twhile (hole < scan_lim &&\n"
        "\t\t\t    vm_radix_iter_lookup(&pages, (vm_pindex_t)(hole_start + hole)) == NULL)\n"
        "\t\t\t\thole++;\n"
        "\t\t}\n"
        "\t\tbreak;\n"
        "\t}\n"
        "\tVM_OBJECT_WUNLOCK(object);\n"
        "\n"
        "\tif (filled > 0) {\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_existing_pages, existing, __ATOMIC_RELAXED);\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_pages, filled, __ATOMIC_RELAXED);\n"
        "\t\treturn (filled);\n"
        "\t}\n"
        "\tif (stop || max_c < 4 || hole < 4)\n"
        "\t\treturn (0);\n"
        "\n"
        "\tfor (ti = 0; ti < 4; ti++) {\n"
        "\t\tu_long cand = xg_vm_sb_ladder[ti];\n"
        "\t\tuint64_t a0, a1, alloc_ns = 0;\n"
        "\n"
        "\t\tif (cand > hole || cand > (u_long)max_c)\n"
        "\t\t\tcontinue;\n"
        "\t\tchunk = cand;\n"
        "\t\ta0 = mach_absolute_time();\n"
        "\t\tcr = xg_vm_run_alloc(chunk, 0, ~(vm_paddr_t)0, PAGE_SIZE, 0,\n"
        "\t\t    VM_MEMATTR_DEFAULT, XG_RUN_PAGES, NULL);\n"
        "\t\ta1 = mach_absolute_time();\n"
        "\t\tif (a1 > a0)\n"
        "\t\t\tabsolutetime_to_nanoseconds(a1 - a0, &alloc_ns);\n"
        "\t\tif (cr != NULL) {\n"
        "\t\t\tif (alloc_ns >= XG_VM_SB_SLOW_NS)\n"
        "\t\t\t\txg_vm_sb_contig_cap_backoff(chunk, true);\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_contig_fallbacks, 1, __ATOMIC_RELAXED);\n"
        "\t\txg_vm_sb_contig_cap_backoff(chunk, false);\n"
        "\t}\n"
        "\tif (cr == NULL)\n"
        "\t\treturn (0);\n"
        "\n"
        "\tif (cr->kva != NULL)\n"
        "\t\tmemset(cr->kva, 0, ptoa(chunk));\n"
        "\telse\n"
        "\t\tfor (i = 0; i < chunk; i++)\n"
        "\t\t\txg_vm_zero(&cr->pages[i]);\n"
        "\tfor (i = 0; i < chunk; i++) {\n"
        "\t\tcr->pages[i].flags |= PG_ZERO;\n"
        "\t\tcr->pages[i].valid = VM_PAGE_BITS_ALL;\n"
        "\t}\n"
        "\n"
        "\tVM_OBJECT_WLOCK(object);\n"
        "\tvm_page_iter_init(&pages, object);\n"
        "\tfor (i = 0; i < chunk; i++) {\n"
        "\t\tvm_pindex_t pindex = (vm_pindex_t)(hole_start + i);\n"
        "\t\tvm_page_t m;\n"
        "\n"
        "\t\tif (vm_radix_iter_lookup(&pages, pindex) != NULL)\n"
        "\t\t\tbreak;\n"
        "\t\tm = &cr->pages[i];\n"
        "\t\tm->busy_lock = VPB_CURTHREAD_EXCLUSIVE;\n"
        "\t\tif (vm_page_iter_insert(m, object, pindex, &pages) != 0) {\n"
        "\t\t\tm->busy_lock = VPB_UNBUSIED;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\t\tif (filled < out_cap) {\n"
        "\t\t\txg_vm_wire(m);\n"
        "\t\t\tout[filled++] = m;\n"
        "\t\t}\n"
        "\t\tatomic_store_rel_int(&m->busy_lock, VPB_UNBUSIED);\n"
        "\t\tused_c++;\n"
        "\t}\n"
        "\tVM_OBJECT_WUNLOCK(object);\n"
        "\n"
        "\tfor (i = used_c; i < chunk; i++)\n"
        "\t\txg_vm_page_release(&cr->pages[i]);\n"
        "\n"
        "\tif (used_c > 0) {\n"
        "\t\tint tidx = xg_vm_sb_tier_index(chunk);\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_contig_runs, 1, __ATOMIC_RELAXED);\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_contig_pages, used_c, __ATOMIC_RELAXED);\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_tier_runs[tidx], 1, __ATOMIC_RELAXED);\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_tier_pages[tidx], used_c, __ATOMIC_RELAXED);\n"
        "\t}\n"
        "\tif (filled > 0)\n"
        "\t\t__atomic_fetch_add(&xg_vm_sb_pages, filled, __ATOMIC_RELAXED);\n"
        "\treturn (filled);\n"
        "}\n"
        "\n"
    )
    assert old_grab in vtxt, f"Expected vm_page_grab_valid anchor not found in {vm_c}"
    vm_c.write_text(vtxt.replace(old_grab, batch_fn + old_grab, 1), encoding="utf-8")

    # 2. shim/src/xnu/xg_kext.cpp: gLowmemCall thread_call + debug.xegfx_shmem / _shmem_contig / _lowmem_mb sysctls
    kext_cpp = wtl_dir / "shim" / "src" / "xnu" / "xg_kext.cpp"
    ktxt = kext_cpp.read_text(encoding="utf-8")

    old_tc = "static thread_call_t gTraceCall;\n"
    new_tc = (
        "static thread_call_t gTraceCall;\n"
        "static thread_call_t gLowmemCall;\n"
        'extern "C" void xg_vm_lowmem_run(void);\n'
        'extern "C" void xg_vm_lowmem_disarm(void);\n'
        "\n"
        "static void\n"
        "xg_lowmem_fire(thread_call_param_t, thread_call_param_t)\n"
        "{\n"
        "\tif (gStage >= 4)\n"
        "\t\txg_vm_lowmem_run();\n"
        "\telse\n"
        "\t\txg_vm_lowmem_disarm();\n"
        "}\n"
        "\n"
        'extern "C" void\n'
        "xg_kext_kick_lowmem(void)\n"
        "{\n"
        "\tif (gStage >= 4 && gLowmemCall != nullptr)\n"
        "\t\tthread_call_enter(gLowmemCall);\n"
        "\telse\n"
        "\t\txg_vm_lowmem_disarm();\n"
        "}\n"
    )
    assert old_tc in ktxt, f"Expected gTraceCall declaration not found in {kext_cpp}"
    ktxt = ktxt.replace(old_tc, new_tc, 1)

    old_oids = "static struct sysctl_oid *const gOids[] = {\n"
    new_oids = (
        'extern "C" int xg_vm_shmem_batch_on, xg_vm_shmem_contig, xg_vm_shmem_contig_eff, xg_vm_lowmem_mb;\n'
        'extern "C" volatile unsigned long xg_vm_npages;\n'
        'extern "C" volatile unsigned long long xg_vm_sb_calls, xg_vm_sb_pages, xg_vm_sb_existing_pages;\n'
        'extern "C" volatile unsigned long long xg_vm_sb_contig_runs, xg_vm_sb_contig_pages;\n'
        'extern "C" volatile unsigned long long xg_vm_sb_contig_fallbacks, xg_vm_sb_contig_backoffs;\n'
        'extern "C" volatile unsigned long long xg_vm_sb_contig_slow, xg_vm_lowmem_kicks, xg_vm_lowmem_runs, xg_vm_lowmem_freed_pages;\n'
        'extern "C" volatile unsigned long long xg_vm_sb_tier_runs[5], xg_vm_sb_tier_pages[5];\n'
        "\n"
        "SYSCTL_INT(_debug, OID_AUTO, xegfx_shmem_contig, CTLFLAG_RW | CTLFLAG_LOCKED, &xg_vm_shmem_contig, 0,\n"
        '    "Max contiguous pages per shmem run (default 16=64K; 512=2M, 128=512K, 4=16K, 0=4K)");\n'
        "SYSCTL_INT(_debug, OID_AUTO, xegfx_lowmem_mb, CTLFLAG_RW | CTLFLAG_LOCKED, &xg_vm_lowmem_mb, 0,\n"
        '    "Watermark in MiB of xg_vm_npages to trigger vm_lowmem shrinkers (default 2048; 0=off)");\n'
        "\n"
        "static int\n"
        "xegfx_shmem_sysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req)\n"
        "{\n"
        "\tchar b[640];\n"
        "\tint n = snprintf(b, sizeof(b),\n"
        '\t    "batch=%d cfg=%d eff=%d calls=%llu pages=%llu existing=%llu contig_runs=%llu contig_pages=%llu "\n'
        '\t    "fallbacks=%llu backoffs=%llu slow=%llu "\n'
        '\t    "t2m=%llu(%llup) t512k=%llu(%llup) t64k=%llu(%llup) t16k=%llu(%llup) t4k=%llu(%llup) "\n'
        '\t    "npages=%lu lowmem_mb=%d kicks=%llu runs=%llu freed=%llu",\n'
        "\t    xg_vm_shmem_batch_on, xg_vm_shmem_contig, xg_vm_shmem_contig_eff, xg_vm_sb_calls, xg_vm_sb_pages,\n"
        "\t    xg_vm_sb_existing_pages, xg_vm_sb_contig_runs, xg_vm_sb_contig_pages, xg_vm_sb_contig_fallbacks,\n"
        "\t    xg_vm_sb_contig_backoffs, xg_vm_sb_contig_slow,\n"
        "\t    xg_vm_sb_tier_runs[0], xg_vm_sb_tier_pages[0], xg_vm_sb_tier_runs[1], xg_vm_sb_tier_pages[1],\n"
        "\t    xg_vm_sb_tier_runs[2], xg_vm_sb_tier_pages[2], xg_vm_sb_tier_runs[3], xg_vm_sb_tier_pages[3],\n"
        "\t    xg_vm_sb_tier_runs[4], xg_vm_sb_tier_pages[4], (unsigned long)xg_vm_npages,\n"
        "\t    xg_vm_lowmem_mb, xg_vm_lowmem_kicks, xg_vm_lowmem_runs, xg_vm_lowmem_freed_pages);\n"
        "\tif (n < 0)\n"
        "\t\treturn EIO;\n"
        "\tif ((size_t)n >= sizeof(b))\n"
        "\t\tn = (int)(sizeof(b) - 1);\n"
        "\treturn SYSCTL_OUT(req, b, (size_t)n + 1);\n"
        "}\n"
        "SYSCTL_PROC(_debug, OID_AUTO, xegfx_shmem, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, 0,\n"
        '    xegfx_shmem_sysctl, "A", "Multi-page shmem tier counters, backoff stats, and vm_lowmem shrinker telemetry");\n'
        "\n"
        + old_oids
    )
    assert old_oids in ktxt, f"Expected gOids array not found in {kext_cpp}"
    ktxt = ktxt.replace(old_oids, new_oids, 1)

    old_gt_oid = "\t&sysctl__debug_xegfx_gt_act,\n"
    new_gt_oid = (
        old_gt_oid
        + "\t&sysctl__debug_xegfx_shmem,\n"
        + "\t&sysctl__debug_xegfx_shmem_contig,\n"
        + "\t&sysctl__debug_xegfx_lowmem_mb,\n"
    )
    assert old_gt_oid in ktxt, f"Expected sysctl__debug_xegfx_gt_act entry not found in {kext_cpp}"
    ktxt = ktxt.replace(old_gt_oid, new_gt_oid, 1)

    old_start_alloc = (
        "\tgTraceCall = thread_call_allocate(xg_trace_fire, nullptr);\n"
        "\tif (!gStageLock || !gWdogCall || !gHoldCall || !gTraceCall || !gLogLock || !gSnapLock)\n"
    )
    new_start_alloc = (
        "\tgTraceCall = thread_call_allocate(xg_trace_fire, nullptr);\n"
        "\tgLowmemCall = thread_call_allocate(xg_lowmem_fire, nullptr);\n"
        "\tif (!gStageLock || !gWdogCall || !gHoldCall || !gTraceCall || !gLowmemCall || !gLogLock || !gSnapLock)\n"
    )
    assert old_start_alloc in ktxt, f"Expected _start thread_call_allocate block not found in {kext_cpp}"
    ktxt = ktxt.replace(old_start_alloc, new_start_alloc, 1)

    old_stop_free = (
        "\tthread_call_cancel(gTraceCall);\n"
        "\tthread_call_free(gTraceCall);\n"
    )
    new_stop_free = (
        old_stop_free
        + "\tthread_call_cancel(gLowmemCall);\n"
        + "\tthread_call_free(gLowmemCall);\n"
    )
    assert old_stop_free in ktxt, f"Expected _stop thread_call_free(gTraceCall) block not found in {kext_cpp}"
    kext_cpp.write_text(ktxt.replace(old_stop_free, new_stop_free, 1), encoding="utf-8")

    # 3. drm-kmod drivers/gpu/drm/i915/gem/i915_gem_shmem.c: batch multi-page shmem allocation path
    shm_c = drm_dir / "drivers" / "gpu" / "drm" / "i915" / "gem" / "i915_gem_shmem.c"
    stxt = shm_c.read_text(encoding="utf-8")
    old_shm_inc = '#include "i915_drv.h"\n'
    new_shm_inc = (
        '#include "i915_drv.h"\n'
        "#ifdef __FreeBSD__\n"
        "extern unsigned long xg_vm_shmem_batch(vm_object_t object, vm_pindex_t start,\n"
        "\t\t\t\t       unsigned long count, vm_page_t *out,\n"
        "\t\t\t\t       unsigned long out_cap);\n"
        "extern void xg_vm_shmem_note_4k(void);\n"
        "#endif\n"
    )
    assert old_shm_inc in stxt, f"Expected i915_drv.h include not found in {shm_c}"
    stxt = stxt.replace(old_shm_inc, new_shm_inc, 1)

    old_loop = "\tsg = st->sgl;\n\tst->nents = 0;\n\tfor (i = 0; i < page_count; i++) {\n"
    new_loop = (
        old_loop
        + "#ifdef __FreeBSD__\n"
        + "\t\tif (!(noreclaim & __GFP_DMA32) && page_count >= 4) {\n"
        + "\t\t\tvm_page_t batch[64];\n"
        + "\t\t\tunsigned long got;\n"
        + "\n"
        + "\t\t\tcond_resched();\n"
        + "\t\t\tgot = xg_vm_shmem_batch(mapping, (vm_pindex_t)i,\n"
        + "\t\t\t\t\t\t(unsigned long)(page_count - i),\n"
        + "\t\t\t\t\t\tbatch, 64);\n"
        + "\t\t\tif (got > 0) {\n"
        + "\t\t\t\tunsigned long b;\n"
        + "\n"
        + "\t\t\t\tfor (b = 0; b < got; b++) {\n"
        + "\t\t\t\t\tstruct folio *bf = page_folio((struct page *)batch[b]);\n"
        + "\t\t\t\t\tunsigned long pfn = folio_pfn(bf);\n"
        + "\n"
        + "\t\t\t\t\tif ((!i && !b) ||\n"
        + "\t\t\t\t\t    sg->length >= max_segment ||\n"
        + "\t\t\t\t\t    pfn != next_pfn) {\n"
        + "\t\t\t\t\t\tif (i || b)\n"
        + "\t\t\t\t\t\t\tsg = sg_next(sg);\n"
        + "\t\t\t\t\t\tst->nents++;\n"
        + "\t\t\t\t\t\tsg_set_folio(sg, bf, PAGE_SIZE, 0);\n"
        + "\t\t\t\t\t} else {\n"
        + "\t\t\t\t\t\tsg->length += PAGE_SIZE;\n"
        + "\t\t\t\t\t}\n"
        + "\t\t\t\t\tnext_pfn = pfn + 1;\n"
        + "\t\t\t\t}\n"
        + "\t\t\t\ti += got - 1;\n"
        + "\t\t\t\tcontinue;\n"
        + "\t\t\t}\n"
        + "\t\t\txg_vm_shmem_note_4k();\n"
        + "\t\t} else {\n"
        + "\t\t\txg_vm_shmem_note_4k();\n"
        + "\t\t}\n"
        + "#endif\n"
    )
    assert old_loop in stxt, f"Expected shmem_sg_alloc_table loop not found in {shm_c}"
    shm_c.write_text(stxt.replace(old_loop, new_loop, 1), encoding="utf-8")
    print("Applied multi-page shmem allocation (2M->512K->64K->16K->4K) + watermark vm_lowmem shrinker.", flush=True)


def download_file(url: str, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "flmh-xegfx-ci"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        dst.write_bytes(resp.read())
    print(f"Downloaded {dst.name} ({dst.stat().st_size} B)", flush=True)


def main():
    baseline = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    wtl_sha = git_shallow_clone(WTL_DIR, "https://github.com/watchthelight-labs/WTLIntelGfx.git", WTL_XENEXT_REV)
    patch_compositor_priority(WTL_DIR)
    patch_gt_min_boot_arg(WTL_DIR)
    patch_irqoff_boot_arg(WTL_DIR)
    patch_sandbox_xgdr(WTL_DIR)
    patch_vmap_prefault_and_kvcalloc(WTL_DIR)
    patch_surf_ticket_xegfx(WTL_DIR)
    drm_sha = git_shallow_clone(XE_SRC / "drm-kmod", "https://github.com/freebsd/drm-kmod.git", DRM_KMOD_REV)
    patch_mtl_power_saving(WTL_DIR, XE_SRC / "drm-kmod")
    patch_media_gt1(WTL_DIR, XE_SRC / "drm-kmod")
    patch_shmem_multipage_and_lowmem(WTL_DIR, XE_SRC / "drm-kmod")
    fbsd_sha = git_shallow_clone(
        XE_SRC / "freebsd",
        "https://github.com/freebsd/freebsd-src.git",
        FREEBSD_SRC_REV,
        sparse_paths=["sys"],
    )

    fw_dir = XE_SRC / "linux-firmware"
    fw_bin, fw_lic = fw_dir / "mtl_guc_70.bin", fw_dir / "LICENSE.i915"
    huc_bin, gsc_bin = fw_dir / "mtl_huc_gsc.bin", fw_dir / "mtl_gsc_1.bin"
    download_file(GUC_FW_URL, fw_bin)
    download_file(GUC_LIC_URL, fw_lic)
    download_file(HUC_FW_URL, huc_bin)
    download_file(GSC_FW_URL, gsc_bin)

    fw_bytes = fw_bin.read_bytes()
    fw_sha = hashlib.sha256(fw_bytes).hexdigest()
    assert len(fw_bytes) == baseline["guc_firmware_size"], (
        f"mtl_guc_70.bin size mismatch: {len(fw_bytes)} != {baseline['guc_firmware_size']}"
    )
    assert fw_sha == baseline["guc_firmware_sha256"], (
        f"mtl_guc_70.bin SHA-256 mismatch: {fw_sha} != {baseline['guc_firmware_sha256']}"
    )
    huc_bytes = huc_bin.read_bytes()
    huc_sha = hashlib.sha256(huc_bytes).hexdigest()
    assert len(huc_bytes) == HUC_FW_SIZE and huc_sha == HUC_FW_SHA256, (
        f"mtl_huc_gsc.bin mismatch: size={len(huc_bytes)} sha={huc_sha}"
    )
    gsc_bytes = gsc_bin.read_bytes()
    gsc_sha = hashlib.sha256(gsc_bytes).hexdigest()
    assert len(gsc_bytes) == GSC_FW_SIZE and gsc_sha == GSC_FW_SHA256, (
        f"mtl_gsc_1.bin mismatch: size={len(gsc_bytes)} sha={gsc_sha}"
    )

    # harness/score.py and tools/stubs.py read ~/src/xe-src
    home_xe_src = Path.home() / "src" / "xe-src"
    home_xe_src.parent.mkdir(parents=True, exist_ok=True)
    created_symlink = False
    if os.environ.get("CI") == "true" or not home_xe_src.exists():
        if home_xe_src.is_symlink() or home_xe_src.is_file():
            home_xe_src.unlink()
        elif home_xe_src.is_dir():
            shutil.rmtree(home_xe_src)
        home_xe_src.symlink_to(XE_SRC)
        created_symlink = True
        print(f"Linked {home_xe_src} -> {XE_SRC}", flush=True)

    try:
        build_ver = subprocess.check_output(["sw_vers", "-buildVersion"], text=True).strip() or "unknown"
        kpi_cache = WORK / "kpi-cache"
        kpi_cache.mkdir(parents=True, exist_ok=True)
        allow_syms = [
            ln.strip()
            for ln in (WTL_DIR / "tools" / "xnu-allow.txt").read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        (kpi_cache / f"kpi-{build_ver}.json").write_text(
            json.dumps(
                {
                    "build": build_ver,
                    "full": True,
                    "exported": {"_" + s: "xnu" for s in allow_syms},
                    "absent": [],
                }
            ),
            encoding="utf-8",
        )

        sdk = find_sdk()
        env = os.environ.copy()
        env.update(
            SDKROOT=str(sdk),
            NO_LINKCHECK="1",
            XEGFX_FW=str(fw_dir),
            XEGFX_KPI_CACHE=str(kpi_cache),
        )

        (WTL_DIR / "out").mkdir(parents=True, exist_ok=True)
        run(["bash", str(WTL_DIR / "build" / "build_xegfx.sh")], env=env)

        kext_dir = WTL_DIR / "out" / "XeGfx.kext"
        binary = kext_dir / "Contents" / "MacOS" / "XeGfx"
        plist_path = kext_dir / "Contents" / "Info.plist"
        res_fw = kext_dir / "Contents" / "Resources" / "mtl_guc_70.bin"
        res_huc = kext_dir / "Contents" / "Resources" / "mtl_huc_gsc.bin"
        res_gsc = kext_dir / "Contents" / "Resources" / "mtl_gsc_1.bin"
        assert binary.is_file(), f"Missing built binary: {binary}"
        assert plist_path.is_file(), f"Missing Info.plist: {plist_path}"
        assert res_fw.is_file(), f"Missing packaged GuC firmware: {res_fw}"
        assert res_huc.is_file() and hashlib.sha256(res_huc.read_bytes()).hexdigest() == HUC_FW_SHA256
        assert res_gsc.is_file() and hashlib.sha256(res_gsc.read_bytes()).hexdigest() == GSC_FW_SHA256
        assert hashlib.sha256(res_fw.read_bytes()).hexdigest() == baseline["guc_firmware_sha256"]

        codesign_bundle(kext_dir)

        bin_bytes = binary.read_bytes()
        missing = [s.decode("utf-8") for s in REQUIRED_STRINGS if s not in bin_bytes]
        assert not missing, f"Built XeGfx missing required strings: {missing}"

        undef = nm_undef_symbols(binary)
        base_undef = set(baseline["undefined_symbols"])
        extra_undef = sorted(set(undef) - base_undef - EXPECTED_NEW_UNDEFINED)

        nm_gu = subprocess.check_output(["xcrun", "nm", "-gUm", str(binary)], text=True)
        defined_ext = sorted({m.group(1) for m in re.finditer(r"\) external (\S+)", nm_gu)})
        defined_non_xg = sorted(s for s in defined_ext if not s.startswith("_xg_"))
        base_def = set(baseline["defined_external_non_xg"])
        extra_def = sorted(set(defined_non_xg) - base_def - EXPECTED_NEW_DEFINED_NON_XG)
        missing_expected_def = sorted(EXPECTED_NEW_DEFINED_NON_XG - set(defined_non_xg))

        info = plistlib.loads(plist_path.read_bytes())
        write_report(
            DIST / "XEGFX-XENEXT-REPORT.json",
            {
                "bundle_id": info.get("CFBundleIdentifier"),
                "bundle_version": info.get("CFBundleVersion"),
                "wtl_xenext_sha": wtl_sha,
                "drm_kmod_sha": drm_sha,
                "freebsd_src_sha": fbsd_sha,
                "sdk": str(sdk),
                "toolchain": toolchain_info(sdk),
                "binary_size": len(bin_bytes),
                "binary_uuid": macho_uuid(binary),
                "binary_sha256": hashlib.sha256(bin_bytes).hexdigest(),
                "guc_firmware_size": res_fw.stat().st_size,
                "guc_firmware_sha256": fw_sha,
                "huc_firmware_size": res_huc.stat().st_size,
                "huc_firmware_sha256": huc_sha,
                "gsc_firmware_size": res_gsc.stat().st_size,
                "gsc_firmware_sha256": gsc_sha,
                "undefined_count": len(undef),
                "baseline_undefined_count": len(base_undef),
                "expected_new_undefined": sorted(EXPECTED_NEW_UNDEFINED),
                "extra_undefined_symbols": extra_undef,
                "defined_external_non_xg_count": len(defined_non_xg),
                "expected_new_defined_non_xg": sorted(EXPECTED_NEW_DEFINED_NON_XG),
                "missing_expected_defined_non_xg": missing_expected_def,
                "extra_defined_non_xg": extra_def,
            },
        )

        assert not extra_undef, f"ABI gate FAILED: extra undefined symbols vs 0.0.48 baseline: {extra_undef}"
        assert not extra_def, f"Shadow gate FAILED: extra defined non-xg symbols vs 0.0.48 baseline: {extra_def}"
        assert not missing_expected_def, f"Missing expected SLPC sysctl symbols: {missing_expected_def}"

        zip_path = DIST / "XeGfx-0.0.48-xenext.zip"
        zip_and_sha256(kext_dir, zip_path)
        print(f"Packaged {zip_path} ({zip_path.stat().st_size} B)", flush=True)
    finally:
        if created_symlink and home_xe_src.is_symlink():
            home_xe_src.unlink()
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()
