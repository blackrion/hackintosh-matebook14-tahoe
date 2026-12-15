#!/usr/bin/env python3
"""OC-GOLDEN rescue slot: seal/verify integrity, staging guard, picker policy and dry-run."""
from __future__ import annotations

import json
import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "platform" / "tools"))

import oc_golden  # noqa: E402


def _tree(root: pathlib.Path) -> pathlib.Path:
    g = root / "EFI" / "OC-GOLDEN"
    (g / "OC").mkdir(parents=True)
    (g / "OpenCore.efi").write_bytes(b"\xcf\xfa\xed\xfe" + b"FAKE-OPENCORE" * 8)
    (g / "OC" / "config.plist").write_bytes(plistlib.dumps({"Misc": {"Boot": {"ShowPicker": True, "Timeout": 5}}}))
    return g


def test_seal_verify_and_tamper() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        g = _tree(root)
        lines = oc_golden.seal(root)
        assert len(lines) == 2 and (g / "SHA256SUMS").stat().st_mode & 0o777 == 0o444
        info = oc_golden.verify(root)
        assert info["files"] == 2 and info["show_picker"] is True
        (g / "OpenCore.efi").write_bytes(b"\xcf\xfa\xed\xfeTAMPERED")
        try:
            oc_golden.verify(root)
        except oc_golden.GoldenError as exc:
            assert "checksum mismatch" in str(exc)
        else:
            raise AssertionError("a tampered OpenCore.efi must fail verification")
    return "PASS: golden seal/verify catches a tampered OpenCore.efi"


def test_stage_source_variants_guard_and_dry_run() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        g = _tree(root / "source")              # source/EFI/OC-GOLDEN
        src_efi = g.parents[1]
        for src in (src_efi, g.parent, g):
            target = root / ("LAB-" + src.name)
            dst = oc_golden.stage(src, target, dry=True)
            assert not dst.exists(), "dry-run must not create the target"
            oc_golden.stage(src, target, dry=False)
            assert (target / "EFI" / "OC-GOLDEN" / "OpenCore.efi").is_file()

        broken = root / "broken"
        (broken / "EFI" / "OC-GOLDEN").mkdir(parents=True)
        (broken / "EFI" / "OC-GOLDEN" / "OpenCore.efi").write_bytes(b"\xcf\xfa\xed\xfe")
        try:
            oc_golden.stage(broken, root / "LAB-broken", dry=True)
        except oc_golden.GoldenError as exc:
            assert "config.plist" in str(exc)
        else:
            raise AssertionError("a golden tree without OC/config.plist must be refused")

        link = root / "repo-link"
        link.symlink_to(REPO, target_is_directory=True)
        try:
            oc_golden.stage(src_efi, link, dry=True)
        except oc_golden.GoldenError as exc:
            assert "protected" in str(exc)
        else:
            raise AssertionError("a symlink into the repository must be refused")
    return "PASS: golden stage accepts all three source layouts, needs config.plist and refuses symlinked repo targets"


def test_seal_dry_run_and_atomic_temp() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        _tree(root)
        lines = oc_golden.seal(root, dry=True)
        assert lines and not (root / "EFI/OC-GOLDEN/SHA256SUMS").exists()
        oc_golden.seal(root, dry=False)
        assert (root / "EFI/OC-GOLDEN/SHA256SUMS").is_file()
        assert not list((root / "EFI/OC-GOLDEN").glob(".SHA256SUMS.*.tmp"))
        cfg = root / "config.plist"
        cfg.write_bytes(plistlib.dumps({"Misc": {"Boot": {"ShowPicker": True}}}))
        oc_golden.picker(cfg, False, dry=False)
        assert not list(root.glob(".config.plist.*.tmp"))
    return "PASS: golden seal has a dry-run and seal/picker leave no writable temporary file"


def test_picker_dry_run_and_reference_guard() -> str:
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "config.plist"
        cfg.write_bytes(plistlib.dumps({"Misc": {"Boot": {"ShowPicker": True, "Timeout": 5}}}))
        boot = oc_golden.picker(cfg, False, timeout=0, dry=True)
        assert boot["ShowPicker"] is True and boot["Timeout"] == 5, "dry-run must not write"
        oc_golden.picker(cfg, False, timeout=0, dry=False)
        saved = plistlib.loads(cfg.read_bytes())["Misc"]["Boot"]
        assert saved["ShowPicker"] is False and saved["Timeout"] == 0
        try:
            oc_golden.picker(REPO / "efi/reference/OC/config.plist", False, dry=True)
        except oc_golden.GoldenError as exc:
            assert "reference" in str(exc)
        else:
            raise AssertionError("the repository reference config must never be edited")
    return "PASS: picker is dry-run safe, writes only external configs and refuses the reference plist"


def test_flmh_cli() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        _tree(root)
        seal = subprocess.run([sys.executable, str(REPO / "flmh"), "golden", "seal", "--target", td],
                              capture_output=True, text=True)
        assert seal.returncode == 0 and "sealed" in seal.stdout
        ver = subprocess.run([sys.executable, str(REPO / "flmh"), "golden", "verify", "--target", td],
                             capture_output=True, text=True)
        assert ver.returncode == 0 and "PASS: golden tree verified" in ver.stdout
        raw = subprocess.check_output([sys.executable, str(REPO / "flmh"), "golden", "verify",
                                       "--target", td, "--json"], text=True)
        assert json.loads(raw)["files"] == 2
        dry = subprocess.run([sys.executable, str(REPO / "flmh"), "golden", "seal", "--target", td, "--dry-run"],
                             capture_output=True, text=True)
        assert dry.returncode == 0 and "DRY-RUN" in dry.stdout and "would seal" in dry.stdout
    return "PASS: ./flmh golden seal/verify works end to end"


def test_uefi_pe32_and_sealed_efi_source() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        sealed_oc = root / "sealed" / "EFI" / "OC"
        sealed_oc.mkdir(parents=True)
        (sealed_oc / "OpenCore.efi").write_bytes(b"MZ\x90\x00" + b"UEFI-PE32-OPENCORE" * 8)
        (sealed_oc / "config.plist").write_bytes(plistlib.dumps({"Misc": {"Boot": {"ShowPicker": True, "Timeout": 5}}}))
        (sealed_oc / "config.plist.old.bak").write_bytes(b"ignored")
        target = root / "USB"
        oc_golden.stage(root / "sealed" / "EFI", target, dry=False)
        assert not (target / "EFI/OC-GOLDEN/OC/config.plist.old.bak").exists()
        oc_golden.seal(target, dry=False)
        info = oc_golden.verify(target)
        assert info["files"] == 3 and info["show_picker"] is True
    return "PASS: real PE32+ MZ OpenCore.efi and sealed EFI/OC source stage, seal and verify cleanly"


def test_usb_kernel_patch_slot() -> str:
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "USB"
        target.mkdir()
        dry = subprocess.run([sys.executable, str(REPO / "flmh"), "usb", "--slot", "lab-ec-ibf-poll",
                              "--target", str(target), "--no-inherit", "--dry-run"],
                             capture_output=True, text=True)
        assert dry.returncode == 0 and "com.apple.driver.AppleACPIEC" in dry.stdout, dry.stdout + dry.stderr
        run = subprocess.run([sys.executable, str(REPO / "flmh"), "usb", "--slot", "lab-ec-ibf-poll",
                              "--target", str(target), "--no-inherit"],
                             capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
        cfg = plistlib.loads((target / "EFI/OC/config.plist").read_bytes())
        patches = cfg["Kernel"]["Patch"]
        assert len(patches) == 1
        p = patches[0]
        assert p["Identifier"] == "com.apple.driver.AppleACPIEC"
        assert p["MinKernel"] == "25.6.0" and p["MaxKernel"] == "25.6.0"
        assert p["Count"] == 1 and p["Enabled"] is True
        assert isinstance(p["Find"], bytes) and isinstance(p["Replace"], bytes)
        assert len(p["Find"]) == 25 and len(p["Replace"]) == 25
        diffs = sum(a != b for a, b in zip(p["Find"], p["Replace"]))
        assert diffs == 3, f"expected 3-byte diff, got {diffs}"
        assert "io=0x6" in cfg["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"].split()
    return "PASS: lab-ec-ibf-poll USB slot stages exact 3-byte AppleACPIEC Kernel->Patch"


def test_usb_invalid_kernel_patch_preserves_target() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        target = root / "USB"
        target.mkdir()
        keep = target / "keep"
        keep.write_bytes(b"untouched")

        def metadata():
            return [(s.st_ino, s.st_mtime_ns, s.st_ctime_ns) for s in (target.stat(), keep.stat())]

        before = metadata()
        cli = [sys.executable, str(REPO / "flmh"), "usb", "--slot", "bad",
               "--target", str(target), "--no-inherit"]
        for key, value, reason in (("find", "zz00", "hex string"),
                                   ("replace", "00", "byte length"),
                                   ("mask", "ff", "byte length"),
                                   ("replace_mask", "ff", "byte length"),
                                   ("comment", None, "string"),
                                   ("count", 2**65, "integer"),
                                   ("count", True, "integer")):
            patch = {"identifier": "test.driver", "find": "0011", "replace": "2233", key: value}
            slot = {"layer": "kernel", "kernel_patch": [patch]}
            (root / "bad.json").write_text(json.dumps(slot), encoding="utf-8")
            for flags in (["--dry-run"], []):
                run = subprocess.run(cli + flags, env={**os.environ, "FLMH_SLOTS_DIR": td},
                                     capture_output=True, text=True)
                assert run.returncode == 2, run
                assert f"kernel_patch[0].{key}" in run.stderr and reason in run.stderr, run
                assert metadata() == before, (key, value, flags)
                assert list(target.iterdir()) == [keep] and keep.read_bytes() == b"untouched", (key, flags)
    return "PASS: invalid kernel patch fields leave USB untouched in dry-run and write modes"


def main() -> int:
    print(test_seal_verify_and_tamper())
    print(test_stage_source_variants_guard_and_dry_run())
    print(test_seal_dry_run_and_atomic_temp())
    print(test_picker_dry_run_and_reference_guard())
    print(test_flmh_cli())
    print(test_uefi_pe32_and_sealed_efi_source())
    print(test_usb_kernel_patch_slot())
    print(test_usb_invalid_kernel_patch_preserves_target())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
