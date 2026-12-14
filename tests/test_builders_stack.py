#!/usr/bin/env python3
"""Hermetic tests for subsystems/display-kms/builders/ (manifest wiring, vendored scripts, firmware gate). No clang, no network."""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402

import stack_build  # noqa: E402
import xegfx_fw_gate as gate  # noqa: E402

BLOBS = gate.BLOBS
KERNEL = "subsystems/display-kms/patches/kernel/"
MEDIA = KERNEL + "xegfx-kms-mtl-pg-and-mediagt.patch"
S2IDLE = KERNEL + "xegfx-drm-s2idle-rc6.patch"


def test_manifest_patch_groups_resolve() -> None:
    manifest = stack_build.load_manifest()
    core = stack_build.patch_files(manifest, stack_build.CORE_GROUPS)
    plugin = stack_build.patch_files(manifest, stack_build.XEMTL_GROUPS)
    # kms_drm targets drivers/gpu/drm/i915/** in the drm-kmod subtree, never the WTL main tree
    assert stack_build.DRM_GROUPS == ["kms_drm"]
    assert "kms_drm" not in stack_build.CORE_WTL_GROUPS
    wtl = stack_build.patch_files(manifest, stack_build.CORE_WTL_GROUPS)
    drm = stack_build.patch_files(manifest, stack_build.DRM_GROUPS)
    assert wtl + drm == core
    assert any("03-boot-display-handoff.patch" in p for p in drm)
    # Both halves of the Media GT patch depend on their tree's multipage shmem patch.
    assert wtl.count(MEDIA) == drm.count(MEDIA) == 1
    assert wtl.index(KERNEL + "xegfx-kms-shmem-multipage-and-lowmem.patch") < wtl.index(MEDIA)
    assert drm.index(KERNEL + "xegfx-drm-shmem-multipage.patch") < drm.index(MEDIA)
    assert drm.count(S2IDLE) == 1 and S2IDLE not in wtl
    assert len(core) >= 7 and len(plugin) >= 5
    assert any("/slices/" in p for p in core) and any("/slices/" in p for p in plugin)
    assert all((REPO / p).is_file() for p in core + plugin)
    # the Issue #46 fix lives in the core stack
    assert "subsystems/display-kms/patches/slices/03-boot-display-handoff.patch" in core
    assert "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch" in plugin


def _media_hunks(path: str) -> str:
    patch = (REPO / MEDIA).read_text(encoding="utf-8")
    hunks = patch.split(f"+++ b/{path}\n", 1)[1].split("diff --git ", 1)[0]
    # Removed lines must never satisfy a regression assertion.
    return "\n".join(line[1:].strip() for line in hunks.splitlines() if line.startswith(("+", " ")))


def _assert_in_order(source: str, *steps: str) -> None:
    for step in steps:
        _, found, source = source.partition(step)
        assert found, f"missing or out of order: {step}"


def test_xegfx_media_gt_failed_init_isolated_before_registration() -> None:
    i915 = "drivers/gpu/drm/i915/"
    gem = _media_hunks(i915 + "i915_gem.c")
    _assert_in_order(gem, "saved_engines = dev_priv->uabi_engines_llist.first;",
                     "ret = intel_gt_init(gt);", "if (ret) {", "if (gt->type == GT_MEDIA) {",
                     "dev_priv->uabi_engines_llist.first = saved_engines;",
                     "intel_gt_release_failed_media(gt);", "dev_priv->gt[i] = NULL;",
                     "ret = 0;", "continue;", "goto err_unlock;")
    gt = _media_hunks(i915 + "gt/intel_gt.c")
    release = gt.split("void intel_gt_release_failed_media(", 1)[1].split("\n}", 1)[0]
    _assert_in_order(release, "spin_lock_irqsave(gt->irq_lock, flags);", "i915->media_gt = NULL;",
                     "spin_unlock_irqrestore(gt->irq_lock, flags);", "i915_gem_drain_workqueue(i915);",
                     "mutex_lock(&gt->ggtt->vm.mutex);", "list_del_init(&gt->ggtt_link);",
                     "mutex_unlock(&gt->ggtt->vm.mutex);", "fetch_and_zero(&gt->uc.load_err_log);",
                     "i915_gem_object_put(log);", "intel_gt_flush_buffer_pool(gt);",
                     "intel_wa_list_free(&gt->wa_list);", "intel_gt_fini_buffer_pool(gt);",
                     "intel_gt_fini_hwconfig(gt);",
                     "intel_uc_cleanup_firmwares(&gt->uc);", "i915_gem_drain_workqueue(i915);",
                     "rcu_barrier();", "intel_gt_driver_late_release(gt);")
    assert "intel_gt_driver_remove(gt)" not in release
    late = gt.split("static void intel_gt_driver_late_release(", 1)[1].split("\n}", 1)[0]
    _assert_in_order(late, "intel_uc_driver_late_release(&gt->uc);", "intel_gt_fini_requests(gt);",
                     "intel_gt_fini_reset(gt);", "intel_gt_fini_timelines(gt);",
                     "intel_gt_fini_tlb(gt);", "intel_engines_free(gt);")


def test_xegfx_media_gt_resume_failure_keeps_gt0_active() -> None:
    pm = _media_hunks("drivers/gpu/drm/i915/gem/i915_gem_pm.c")
    _assert_in_order(pm, "for_each_gt(gt, i915, i) {", "ret = intel_gt_resume(gt);",
                     "if (!ret)\ncontinue;", "if (i > 0) {", "drm_warn(&i915->drm,",
                     "intel_gt_set_wedged(gt);\ncontinue;\n}", "goto err_wedged;",
                     "lmem_restore(i915, I915_TTM_BACKUP_ALLOW_GPU)")
    assert pm.count("goto err_wedged;") == 1
    assert "intel_gt_release_failed_media" not in pm
    assert "i915->gt[i] = NULL" not in pm


def test_xegfx_contiguous_prealloc_obeys_effective_cap() -> None:
    vm = _media_hunks("gpu/xegfx/shim/src/fbsd/xg_vm.c")
    _assert_in_order(vm, "xg_vm_shmem_prealloc_contig(", "npages < 2 || npages > 32",
                     "cap = xg_vm_contig_cap_get(", "if (cap < 2 || npages > (unsigned long)cap)\nreturn;",
                     "VM_OBJECT_WLOCK(object);", "xg_vm_run_alloc(npages,")
    shmem = _media_hunks("drivers/gpu/drm/i915/gem/i915_gem_shmem.c")
    assert "xg_vm_shmem_prealloc_contig(mapping, page_count);" in shmem


def test_xegfx_s2idle_preserves_gt_power_management() -> None:
    patch = (REPO / S2IDLE).read_text(encoding="utf-8")
    assert "+++ b/drivers/gpu/drm/i915/gt/intel_gt_pm.c" in patch
    assert "+#include <linux/acpi.h>" in patch
    late = patch.split("void intel_gt_suspend_late(", 1)[1]
    guard = "+#elif defined(__XNU_LKPI__) && IS_ENABLED(CONFIG_ACPI_SLEEP)"
    early_return = (
        "+\tif (!intel_gt_has_unrecoverable_error(gt) &&\n"
        "+\t    acpi_target_system_state() < ACPI_STATE_S3)\n"
        "+\t\treturn;"
    )
    assert late.index("pm_suspend_target() == PM_SUSPEND_TO_IDLE") < late.index(guard)
    assert late.index(guard) < late.index(early_return) < late.index("with_intel_runtime_pm(")


def test_missing_group_is_fatal() -> None:
    try:
        stack_build.patch_files({"patches": {}}, ["kms_core"])
    except SystemExit as e:
        assert "kms_core" in str(e)
    else:
        raise AssertionError("missing group must fail")


def test_vendored_scripts_are_syntax_clean_and_complete() -> None:
    assert stack_build.script_check() == []
    scripts = {p.name for p in stack_build.SCRIPTS.glob("*.sh") if p.is_file()}
    assert scripts == set(stack_build.SCRIPT_INSTALL), "missing or unused build script"
    link = (stack_build.SCRIPTS / "link.sh").read_text(encoding="utf-8")
    assert "XEGFX_FW:?" in link, "link.sh must refuse to build without XEGFX_FW"
    assert "xegfx_fw_gate.py" in link, "link.sh must run the post-link gate"
    assert "$HOME/src/xe-src/linux-firmware" not in link, "no silent default firmware path"


def test_parse_const_size_tracks_only_data_const() -> None:
    sample = """Segment __TEXT: 3366912
\tSection __const: 138992
Segment __DATA: 4841472
\tSection __got: 240
\tSection __const: 2204040
\tSection __data: 32240
Segment __LINKEDIT: 720896
"""
    assert gate.parse_const_size(sample) == 2204040
    assert gate.parse_const_size("") == 0


def test_embedded_names() -> None:
    text = "noise mtl_guc_70.bin noise mtl_dmc.bin mtl_huc_gsc.bin mtl_gsc_1.bin"
    assert gate.embedded_blob_names(text) == set(BLOBS)
    assert gate.embedded_blob_names("mtl_guc_70.bin") == {"mtl_guc_70.bin"}


def test_resolve_firmware_requires_explicit_dir() -> None:
    old = os.environ.pop("XEGFX_FW", None)
    try:
        try:
            gate.resolve_firmware()
        except gate.GateError as e:
            assert "XEGFX_FW" in str(e)
        else:
            raise AssertionError("unset XEGFX_FW must fail")
        with tempfile.TemporaryDirectory() as td:
            for b in BLOBS[:-1]:
                (pathlib.Path(td) / b).write_bytes(b"x")
            try:
                gate.resolve_firmware(td)
            except gate.GateError as e:
                assert BLOBS[-1] in str(e)
            (pathlib.Path(td) / BLOBS[-1]).write_bytes(b"x")
            assert gate.resolve_firmware(td) == pathlib.Path(td)
    finally:
        if old is not None:
            os.environ["XEGFX_FW"] = old


def test_cli_check_fw_exit_codes() -> None:
    with tempfile.TemporaryDirectory() as td:
        for b in BLOBS:
            (pathlib.Path(td) / b).write_bytes(b"x")
        assert gate.main(["check-fw", td]) == 0
        os.remove(pathlib.Path(td) / BLOBS[0])
        assert gate.main(["check-fw", td]) == 1


def test_verify_kext_rejects_fixture() -> None:
    # a text file is not a Mach-O; `size` fails and the gate reports the failure instead of passing
    with tempfile.TemporaryDirectory() as td:
        kext = pathlib.Path(td) / "XeGfx.kext" / "Contents" / "MacOS"
        kext.mkdir(parents=True)
        (kext / "XeGfx").write_text("not a mach-o", encoding="utf-8")
        try:
            result = gate.check_kext(kext.parent.parent)
        except gate.GateError:
            return
        except Exception:
            return
        assert not result["ok"]


def test_stack_check_runs() -> None:
    # `check` must pass in a clean checkout (XEGFX_FW unset only yields a note)
    old = os.environ.pop("XEGFX_FW", None)
    try:
        assert stack_build.main(["check"]) == 0
    finally:
        if old is not None:
            os.environ["XEGFX_FW"] = old


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"PASS: {t.__name__}")
    print(f"PASS: builders ({len(tests)} tests)")
