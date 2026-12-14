#!/usr/bin/env python3
"""Phase 3B: nine orthogonal graphics slices, manifest routing and thin-hook markers."""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402

import stack_build  # noqa: E402
import upstream_canary as canary  # noqa: E402

MANIFEST = json.loads((REPO / "platform/manifest.json").read_text(encoding="utf-8"))
SLICES = MANIFEST["patch_slices"]


def test_nine_slices_and_manifest_routing() -> str:
    assert len(SLICES) == 9, f"expected 9 slices, got {len(SLICES)}"
    ids = [s["id"] for s in SLICES]
    assert ids == sorted(ids), "slice ids must stay in application order"
    files = []
    for s in SLICES:
        assert s["files"], f"slice {s['id']} has no file"
        for rel in s["files"]:
            p = REPO / rel
            assert p.is_file(), rel
            text = p.read_text(encoding="utf-8")
            assert "\r\n" not in text, f"{rel} must use LF line endings"
            assert "@@" in text, f"{rel} has no hunks"
            files.append(rel)
    assert len(files) == 9, "one physical patch per slice"
    assert not list((REPO / "subsystems/display-kms/patches").glob("*.patch")), \
        "old top-level graphics patches must be gone"
    core = stack_build.patch_files(MANIFEST, stack_build.CORE_WTL_GROUPS)
    drm = stack_build.patch_files(MANIFEST, stack_build.DRM_GROUPS)
    plugin = stack_build.patch_files(MANIFEST, stack_build.XEMTL_GROUPS)
    assert "01-board-identity.patch" in " ".join(core)
    assert "03-boot-display-handoff.patch" in " ".join(drm)
    assert "09-xemtl-render-correctness.patch" in " ".join(plugin)
    return "PASS: 9 slices, manifest groups and builder routing"


def test_canary_routes_slices_to_each_tree() -> str:
    targets = {t["name"]: t for t in canary.load_targets(MANIFEST)}
    assert any("03-boot-display-handoff.patch" in p for p in targets["WTLNvidiaGfx"]["patches"])
    assert any("03-boot-display-handoff.patch" in p for p in targets["drm-kmod"]["patches"])
    assert any("09-xemtl-render-correctness.patch" in p for p in targets["WTLNvidiaGfx-plugin"]["patches"])
    assert targets["WTLNvidiaGfx"]["includes"] == ["gpu/**", "kexts/**", "tools/**", "flmh_board_mtl.h"]
    assert targets["drm-kmod"]["includes"] == ["drivers/**"]
    assert targets["WTLNvidiaGfx-plugin"]["includes"] == ["plugin/**"]
    assert len(targets["WTLNvidiaGfx"]["patches"]) == len(set(targets["WTLNvidiaGfx"]["patches"])), \
        "a slice routed to several groups must be applied once per tree"
    return "PASS: upstream canary routes the same slice to the right tree exactly once"


def test_slice_markers() -> str:
    s1 = (REPO / "subsystems/display-kms/patches/slices/01-board-identity.patch").read_text(encoding="utf-8")
    s3 = (REPO / "subsystems/display-kms/patches/slices/03-boot-display-handoff.patch").read_text(encoding="utf-8")
    s4 = (REPO / "subsystems/display-kms/patches/slices/04-s0ix-power.patch").read_text(encoding="utf-8")
    s8 = (REPO / "subsystems/display-kms/patches/slices/08-xemtl-safety-video-qos.patch").read_text(encoding="utf-8")
    s9 = (REPO / "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch").read_text(encoding="utf-8")
    assert "flmh_board_mtl.h" in stack_build.CORE_INCLUDES, \
        "build-core must route the root board header added by slice 01"
    for needle in ("flmh_board_mtl.h", "FLMH_BOARD_DEVICE_ID_MTL", "FLMH_BOARD_DEVICE_ID_MTL_ALT"):
        assert needle in s1, f"slice 01 missing {needle}"
    for needle in ("tools/m4a2-bootguard.sh", "drivers/gpu/drm/i915", "FLMH_BOARD_BOOST_US", "shutdown=clean",
                   "xg_kms_prewarm_work_fn", "queue_work(system_unbound_wq, &gXgKmsPrewarmWork)",
                   "queued %ux%u for atomic first-frame handoff"):
        assert needle in s3, f"slice 03 missing {needle}"
    for needle in ("xg_dyn_psr_init", "xg_dyn_psr_idle_work_fn", "xg_i915_pm_diag_text",
                   "DG1_DMC_DEBUG_DC5_COUNT", "EDP_PSR_STATUS", "intel_dmc_enable_pipe",
                   "intel_crtc_vblank_on", "xegfx_pm_diag", "xegfx.dyn_psr"):
        assert needle in s4, f"slice 04 missing {needle}"
    for needle in ("NVMTLQoS.h", "NVMTLQoS.m", "nvmtl_qos_classify", "nvmtl_qos_commit_gate",
                   "VK_QUEUE_GLOBAL_PRIORITY_MEDIUM_KHR", "VK_QUEUE_GLOBAL_PRIORITY_LOW_KHR",
                   "xemtl_accel_registry_id", "VTDecoderMetalRegistryID"):
        assert needle in s8, f"slice 08 missing {needle}"
    for needle in ("nvmtlSnapCopyForDraw", "_snapPend", "nvmtl_vk_cmd_copy_image(&_cb->_c, t, cx, cy, sn, cx, cy, cw, ch)",
                   "_ccsDefer", "texture barrier: self-read snapshot refreshed",
                   "kGLIntelCaps", "IOSurfaceGetBaseAddressOfPlane", "clflushopt"):
        assert needle in s9, f"slice 09 missing {needle}"
    assert "/private/tmp/xemtl-no-selfsnap" not in s9, "selfsnap /tmp sentinel must stay removed"
    return "PASS: board, boot/boost, QoS and selfsnap/CCS slice markers are present"


def main() -> int:
    print(test_nine_slices_and_manifest_routing())
    print(test_canary_routes_slices_to_each_tree())
    print(test_slice_markers())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
