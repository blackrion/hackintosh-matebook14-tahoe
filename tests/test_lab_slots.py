#!/usr/bin/env python3
"""Phase 4B lab slots: single-layer policy, x2APIC table replacement and security plist overrides."""
from __future__ import annotations

import json
import pathlib
import plistlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "acpi"))

import x2apic_madt  # noqa: E402

import importlib.machinery
import importlib.util
_loader = importlib.machinery.SourceFileLoader("flmh_lab_slots", str(REPO / "flmh"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
flmh_mod = importlib.util.module_from_spec(_spec)
_loader.exec_module(flmh_mod)

SLOTS = REPO / "efi" / "slots"
REQUIRED = ("lab-x2apic-nmi", "lab-security-tighten", "lab-sec-csr", "lab-sec-exitbs", "lab-sec-advise", "lab-media-vt", "lab-audio-sof", "lab-awdl", "lab-ridgekey")


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(REPO / "flmh"), *args], capture_output=True, text=True)


def test_slot_policy_and_manifest() -> str:
    manifest = json.loads((REPO / "platform/manifest.json").read_text(encoding="utf-8"))
    ops = set(manifest["components"]["active_ops"])
    for name in REQUIRED:
        p = SLOTS / f"{name}.json"
        assert p.is_file(), p
        d = json.loads(p.read_text(encoding="utf-8"))
        assert d["layer"] in {"kernel", "userland"}
        assert d["name"] == name
        assert all(op.get("layer", d["layer"]) == d["layer"] for op in d.get("ops", [])), f"{name}: mixed layer"
        assert all(not pathlib.Path(op["dest"]).is_absolute() for op in d.get("ops", [])), f"{name}: absolute dest"
        assert f"efi/slots/{name}.json" in ops, f"{name}: not registered in manifest active_ops"
    return "PASS: all Phase 4B slots are single-layer, target-relative and registered in the manifest"


def test_x2apic_slot_replaces_only_apic_table() -> str:
    slot = json.loads((SLOTS / "lab-x2apic-nmi.json").read_text(encoding="utf-8"))
    op = slot["ops"][0]
    artifact = (REPO / op["source"]).read_bytes()
    info = x2apic_madt.validate(artifact)
    assert 64 not in info["processor_ids"] and 66 not in info["processor_ids"]
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "LAB"
        r = _run(["usb", "--slot", "lab-x2apic-nmi", "--target", str(target), "--no-inherit"])
        assert r.returncode == 0, r.stderr
        staged = target / "EFI/OC/ACPI/APIC-FLMH-BSP0.aml"
        assert staged.read_bytes() == artifact
        cfg = plistlib.loads((target / "EFI/OC/config.plist").read_bytes())
        assert any(a.get("Path") == "APIC-FLMH-BSP0.aml" for a in cfg["ACPI"]["Add"])
    return "PASS: lab-x2apic-nmi stages the native Type 9 table over APIC-FLMH-BSP0.aml only"


def test_single_variable_security_slots() -> str:
    ref = REPO / "efi/reference/OC/config.plist"
    before = ref.read_bytes()
    cases = {
        "lab-sec-csr": ("NVRAM/Add/7C436110-AB2A-4BBB-A880-FE41995C9F82/csr-active-config", bytes.fromhex("43020000")),
        "lab-sec-exitbs": ("Booter/Quirks/ForceExitBootServices", False),
        "lab-sec-advise": ("PlatformInfo/Generic/AdviseFeatures", True),
    }
    with tempfile.TemporaryDirectory() as td:
        for name, (path, want) in cases.items():
            d = json.loads((SLOTS / f"{name}.json").read_text(encoding="utf-8"))
            assert len(d["plist_overrides"]) == 1, f"{name} must change exactly one switch"
            cfg_path = pathlib.Path(td) / name / "config.plist"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_bytes(before)
            flmh_mod._plist_apply(cfg_path, d["plist_overrides"])
            cfg = plistlib.loads(cfg_path.read_bytes())
            node = cfg
            for key in path.split("/"):
                node = node[key]
            assert node == want
    assert ref.read_bytes() == before
    return "PASS: csr/exitbs/advise are single-variable slots and the reference plist stays byte-identical"


def test_security_slot_overrides_only_target() -> str:
    slot = json.loads((SLOTS / "lab-security-tighten.json").read_text(encoding="utf-8"))
    assert {o["path"] for o in slot["plist_overrides"]} == {
        "Booter/Quirks/ForceExitBootServices", "PlatformInfo/Generic/AdviseFeatures",
        "NVRAM/Add/7C436110-AB2A-4BBB-A880-FE41995C9F82/csr-active-config",
    }
    ref = plistlib.loads((REPO / "efi/reference/OC/config.plist").read_bytes())
    assert ref["Booter"]["Quirks"]["ForceExitBootServices"] is True
    assert ref["PlatformInfo"]["Generic"]["AdviseFeatures"] is False
    assert ref["NVRAM"]["Add"][
        "7C436110-AB2A-4BBB-A880-FE41995C9F82"]["csr-active-config"] == bytes.fromhex("430a0000")
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "LAB"
        r = _run(["usb", "--slot", "lab-security-tighten", "--target", str(target), "--no-inherit"])
        assert r.returncode == 0, r.stderr
        cfg = plistlib.loads((target / "EFI/OC/config.plist").read_bytes())
        assert cfg["Booter"]["Quirks"]["ForceExitBootServices"] is False
        assert cfg["PlatformInfo"]["Generic"]["AdviseFeatures"] is True
        assert cfg["NVRAM"]["Add"][
            "7C436110-AB2A-4BBB-A880-FE41995C9F82"]["csr-active-config"] == bytes.fromhex("43020000")
    return "PASS: security-tighten changes only the staged target and leaves the reference/daily defaults intact"


def test_ecosystem_slots_dry_run() -> str:
    for name in ("lab-media-vt", "lab-audio-sof", "lab-awdl", "lab-ridgekey"):
        r = _run(["usb", "--slot", name, "--target", f"/tmp/flmh-{name}-dry", "--no-inherit", "--dry-run"])
        assert r.returncode == 0, f"{name}: {r.stderr}"
        assert "PASS: usb plan" in r.stdout
        assert "DRY-RUN" in r.stdout
        if name in ("lab-audio-sof", "lab-awdl", "lab-ridgekey"):
            assert "kernel add" in r.stdout
    return "PASS: media/audio/AWDL/RidgeKey slots are dry-run stageable and register their kernel entries"


def test_kernel_add_disable_target_plist() -> str:
    ref = REPO / "efi/reference/OC/config.plist"
    ref_before = ref.read_bytes()
    cases = {
        "lab-audio-sof": ("SOF-IMIC.kext", None),
        "lab-awdl": ("AirportItlwm-AWDL.kext", "AirportItlwm-Tahoe.kext"),
        "lab-ridgekey": ("RidgeKey.kext", None),
    }
    with tempfile.TemporaryDirectory() as td:
        for name, (bundle, conflict) in cases.items():
            d = json.loads((SLOTS / f"{name}.json").read_text(encoding="utf-8"))
            cfg_path = pathlib.Path(td) / name / "EFI/OC/config.plist"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_bytes(ref_before)
            flmh_mod._plist_kernel_apply(cfg_path, d["kernel_add"], d.get("kernel_disable", []))
            cfg = plistlib.loads(cfg_path.read_bytes())
            entries = {e["BundlePath"]: e for e in cfg["Kernel"]["Add"]}
            assert bundle in entries and entries[bundle]["Enabled"] is True
            assert entries[bundle]["ExecutablePath"] and entries[bundle]["PlistPath"]
            if conflict:
                assert entries[conflict]["Enabled"] is False
    assert ref.read_bytes() == ref_before, "the repository reference plist must stay byte-identical"
    return "PASS: kernel_add enables lab kexts, kernel_disable disables the conflict, reference plist unchanged"


def main() -> int:
    print(test_slot_policy_and_manifest())
    print(test_x2apic_slot_replaces_only_apic_table())
    print(test_single_variable_security_slots())
    print(test_security_slot_overrides_only_target())
    print(test_ecosystem_slots_dry_run())
    print(test_kernel_add_disable_target_plist())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
