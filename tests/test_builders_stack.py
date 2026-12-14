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
    assert any("xegfx-drm-shmem-multipage.patch" in p for p in drm)
    assert len(core) >= 7 and len(plugin) >= 5
    assert any("/slices/" in p for p in core) and any("/slices/" in p for p in plugin)
    assert all((REPO / p).is_file() for p in core + plugin)
    # the Issue #46 fix lives in the core stack
    assert "subsystems/display-kms/patches/slices/03-boot-display-handoff.patch" in core
    assert "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch" in plugin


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
