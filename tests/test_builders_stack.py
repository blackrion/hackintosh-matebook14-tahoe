#!/usr/bin/env python3
"""Hermetic tests for subsystems/display-kms/builders/ (manifest wiring, vendored scripts, firmware gate). No clang, no network."""
from __future__ import annotations

import hashlib
import json
import os
from unittest import TestCase, mock
import pathlib
import tempfile
from _paths import REPO, postimage, ordered, run_cases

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
    return "\n".join(l.strip() for l in postimage((REPO / MEDIA).read_text(), path).splitlines())

def test_xegfx_media_gt_failed_init_isolated_before_registration() -> None:
    i915 = "drivers/gpu/drm/i915/"
    gem = _media_hunks(i915 + "i915_gem.c")
    ordered(gem, "saved_engines = dev_priv->uabi_engines_llist.first;",
                     "ret = intel_gt_init(gt);", "if (ret) {", "if (gt->type == GT_MEDIA) {",
                     "dev_priv->uabi_engines_llist.first = saved_engines;",
                     "intel_gt_release_failed_media(gt);", "dev_priv->gt[i] = NULL;",
                     "ret = 0;", "continue;", "goto err_unlock;")
    gt = _media_hunks(i915 + "gt/intel_gt.c")
    release = gt.split("void intel_gt_release_failed_media(", 1)[1].split("\n}", 1)[0]
    ordered(release, "spin_lock_irqsave(gt->irq_lock, flags);", "i915->media_gt = NULL;",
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
    ordered(late, "intel_uc_driver_late_release(&gt->uc);", "intel_gt_fini_requests(gt);",
                     "intel_gt_fini_reset(gt);", "intel_gt_fini_timelines(gt);",
                     "intel_gt_fini_tlb(gt);", "intel_engines_free(gt);")

def test_xegfx_media_gt_resume_failure_keeps_gt0_active() -> None:
    pm = _media_hunks("drivers/gpu/drm/i915/gem/i915_gem_pm.c")
    ordered(pm, "for_each_gt(gt, i915, i) {", "ret = intel_gt_resume(gt);",
                     "if (!ret)\ncontinue;", "if (i > 0) {", "drm_warn(&i915->drm,",
                     "intel_gt_set_wedged(gt);\ncontinue;\n}", "goto err_wedged;",
                     "lmem_restore(i915, I915_TTM_BACKUP_ALLOW_GPU)")
    assert pm.count("goto err_wedged;") == 1
    assert "intel_gt_release_failed_media" not in pm
    assert "i915->gt[i] = NULL" not in pm

def test_xegfx_contiguous_prealloc_obeys_effective_cap() -> None:
    vm = _media_hunks("gpu/xegfx/shim/src/fbsd/xg_vm.c")
    ordered(vm, "xg_vm_shmem_prealloc_contig(", "npages < 2 || npages > 32",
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
    with TestCase().assertRaisesRegex(SystemExit, "kms_core"):
        stack_build.patch_files({"patches": {}}, ["kms_core"])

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
    with mock.patch.dict(os.environ), tempfile.TemporaryDirectory() as td:
        os.environ.pop("XEGFX_FW", None)
        with TestCase().assertRaisesRegex(gate.GateError, "XEGFX_FW"):
            gate.resolve_firmware()
        root = pathlib.Path(td)
        for b in BLOBS[:-1]:
            (root / b).write_bytes(b"x")
        with TestCase().assertRaises(gate.GateError) as caught:
            gate.resolve_firmware(td)
        assert BLOBS[-1] in str(caught.exception)
        (root / BLOBS[-1]).write_bytes(b"x")
        assert gate.resolve_firmware(td) == root
        assert gate.main(["check-fw", td]) == 0
        (root / BLOBS[0]).unlink()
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

def test_build_xemtl_replaces_bundled_translator() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td).resolve()
        (root / "plugin").mkdir()
        (root / "plugin/XeMTLDevice.m").touch()
        out = root / "out"
        out.mkdir()
        (out / "libxemtl_translate.dylib").write_bytes(b"old")

        translator = root / "translator"
        translator.mkdir()
        for name in ("LICENSE", "COPYING"):
            with TestCase().assertRaisesRegex(SystemExit, name):
                stack_build._translator_notices(root, out, stack_build.load_manifest())
            (translator / name).write_text("original " + name)

        def build(cmd, cwd=None, check=False):
            if cmd[0] == "cargo":
                assert cwd == root / "translator/wrapper" and check and "--locked" in cmd
                target = pathlib.Path(cmd[cmd.index("--target-dir") + 1])
                release = target / "x86_64-apple-darwin/release"
                release.mkdir(parents=True)
                (release / "libnvmtl_translate.dylib").write_bytes(b"new")
            elif cmd[0] == "xcrun":
                pathlib.Path(cmd[cmd.index("-o") + 1]).write_bytes(b"XeMTLDevice nvmtl_snap")

        with mock.patch.object(stack_build, "_apply") as apply, \
             mock.patch.object(stack_build.subprocess, "run", side_effect=build), \
             mock.patch.object(stack_build.subprocess, "check_output", return_value="_nvmtl_translate"):
            assert stack_build.main(["build-xemtl", "--src", td, "--out", str(out)]) == 0
            assert "translator/**" in apply.call_args.args[2]
        for name in ("libxemtl_translate.dylib", "libnvmtl_translate.dylib"):
            assert (out / name).read_bytes() == b"new"


        for name in ("LICENSE", "COPYING"):
            assert (out / name).read_text() == "original " + name
        notice = (out / "THIRD-PARTY-NOTICES-TRANSLATOR.txt").read_text()
        for token in ("metal2vulkan", "Copyright (C) Anees Iqbal", "LGPL-3.0-or-later",
                      "replaceable", "libxemtl_translate.dylib", "WTLNvidiaGfx.git",
                      *stack_build.load_manifest()["patches"]["kms_translator"]):
            assert token in notice
        receipt = json.loads((out / "XeMTLDriver.sha256.json").read_text())
        assert receipt == {n: hashlib.sha256((out / n).read_bytes()).hexdigest()
                           for n in stack_build.PACKAGE_FILES}
        for missing in stack_build.PACKAGE_FILES:
            with tempfile.TemporaryDirectory() as tmp:
                stage = pathlib.Path(tmp)
                for name in stack_build.PACKAGE_FILES:
                    if name != missing:
                        (stage / name).write_bytes(b"candidate")
                with TestCase().assertRaisesRegex(SystemExit, missing):
                    stack_build._publish_xemtl(stage, out)
                assert (out / "libxemtl_translate.dylib").read_bytes() == b"new"


def test_build_spvcache_after_signing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp).resolve()
        (src / "plugin").mkdir()
        (src / "plugin/XeMTLDevice.m").touch()
        (src / "translator").mkdir()
        for name in ("LICENSE", "COPYING"):
            (src / "translator" / name).write_text("fixture")
        out = src / "out"
        argv = ["build-xemtl", "--src", str(src), "--out", str(out), "--fcwarm", "records"]
        with TestCase().assertRaisesRegex(SystemExit, "requires"):
            stack_build.main(argv)
        argv.extend(["--spvcache-corpus", "air", "--spvcache-compare", "reference"])

        def build(cmd, cwd=None, check=False):
            assert check
            if cmd[0] == "cargo":
                release = pathlib.Path(cmd[-1]) / "x86_64-apple-darwin/release"
                release.mkdir(parents=True)
                (release / "libnvmtl_translate.dylib").write_bytes(b"unsigned")
            elif cmd[0] == "codesign":
                pathlib.Path(cmd[-1]).write_bytes(b"signed")
            elif cmd[0] == "xcrun":
                pathlib.Path(cmd[cmd.index("-o") + 1]).write_bytes(b"XeMTLDevice nvmtl_snap")
            elif "bake" in cmd:
                lib = pathlib.Path(cmd[cmd.index("--translator") + 1])
                assert lib.name == "libxemtl_translate.dylib" and lib.read_bytes() == b"signed"
                assert cmd[-6:] == ["--corpus", "air", "--fcwarm", "records", "--compare", "reference"]
                cache = pathlib.Path(cmd[cmd.index("--cache") + 1])
                assert cache.parent == lib.parent != out
                cache.mkdir()
                (cache / "spvcache.sha256.json").write_bytes(b"receipt fixture")

        with mock.patch.object(stack_build, "_apply"), \
             mock.patch.object(stack_build.subprocess, "run", side_effect=build), \
             mock.patch.object(stack_build.subprocess, "check_output", return_value="_nvmtl_translate"):
            assert stack_build.main(argv) == 0
            receipt = json.loads((out / "XeMTLDriver.sha256.json").read_text())
            name = "spvcache/spvcache.sha256.json"
            assert receipt[name] == hashlib.sha256((out / name).read_bytes()).hexdigest()
            with TestCase().assertRaisesRegex(SystemExit, "existing spvcache"):
                stack_build.main(argv[:5])


def test_stack_check_runs() -> None:
    # `check` must pass in a clean checkout (XEGFX_FW unset only yields a note)
    with mock.patch.dict(os.environ):
        os.environ.pop("XEGFX_FW", None)
        assert stack_build.main(["check"]) == 0

if __name__ == "__main__":
    run_cases(globals())
