#!/usr/bin/env python3
"""Offline tests for the ./flmh CLI (dry-run, mixed-layer refusal, snapshot order, USB SMBIOS isolation)."""
from __future__ import annotations

import json
import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile
from _paths import REPO, run_cases
FLMH = REPO / "flmh"

def run(args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    e = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, str(FLMH), *args], capture_output=True, text=True, env=e, cwd=str(REPO))

def write_slot(dirpath, name, data):
    dirpath.mkdir(parents=True, exist_ok=True)
    (dirpath / f"{name}.json").write_text(json.dumps(data))

def make_esp(root: pathlib.Path, cfg: dict, under_efi: bool) -> pathlib.Path:
    esp = root / "OC_ESP"
    d = esp / "EFI" / "OC" if under_efi else esp / "OC"
    d.mkdir(parents=True)
    (d / "config.plist").write_bytes(plistlib.dumps(cfg))
    return esp

SMBIOS = {"PlatformInfo": {"Generic": {"SystemProductName": "MacBookPro16,1",
                                        "SystemSerialNumber": "C02TEST0001",
                                        "MLB": "MLBTEST0001",
                                        "SystemUUID": "11111111-2222-3333-4444-555555555555",
                                        "ROM": b"\x01\x02\x03\x04\x05\x06"}}}

def test_help() -> None:
    r = run(["--help"])
    assert r.returncode == 0
    for cmd in ("check", "docs", "build", "deploy", "usb"):
        assert cmd in r.stdout and run([cmd, "--help"]).returncode == 0, cmd

def test_build_requires_source():
    with tempfile.TemporaryDirectory() as td:
        r = run(["build", "--out", td])
        assert r.returncode == 2 and "--src" in r.stderr and "--xemtl-src" in r.stderr
        assert not any(pathlib.Path(td).iterdir())

def _load_flmh():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("flmh_test_mod", str(REPO / "flmh"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod

def test_lab_s0ix_slot_boot_args() -> None:
    slot = json.loads((REPO / "efi/slots/lab-s0ix.json").read_text(encoding="utf-8"))
    assert slot["layer"] == "kernel"
    mask = "s0ixltrignore=0x02000000"
    assert slot["boot_args_add"] == ["-s0ixlpssd3", "-s0ixecfilter", "-s0ixtpmidle", mask]
    mod = _load_flmh()
    assert mod._boot_args_edit({}, slot["boot_args_add"], slot["boot_args_remove"]) == slot["boot_args_add"]
    cfg = plistlib.loads((REPO / "efi/reference/OC/config.plist").read_bytes())
    nv = cfg["NVRAM"]["Add"][mod.BOOT_GUID]
    ref = nv["boot-args"].split()
    assert not any(t.split("=", 1)[0] == "s0ixltrignore" for t in ref)
    for path in (REPO / "efi/slots").glob("*.json"):
        if path.stem != "lab-s0ix":
            args = json.loads(path.read_text()).get("boot_args_add", [])
            assert not any(t.startswith("s0ixltrignore=") for t in args), path
    assert "-s0ixpmcdump" not in ref and {"-s0ixl12", "-s0ixl12noclkpm"} <= set(ref)
    nv["boot-args"] += " -s0ixpmcdump s0ixltrignore=0x1"
    for _ in range(2):
        toks = mod._boot_args_edit(cfg, slot["boot_args_add"], slot["boot_args_remove"])
        assert [t for t in toks if t.startswith("s0ixltrignore=")] == [mask]
        assert "-s0ixpmcdump" not in toks
    assert "-s0ixlpssd3" in toks and "-s0ixecfilter" in toks and "-s0ixtpmidle" in toks
    assert cfg["NVRAM"]["Add"][mod.BOOT_GUID]["boot-args"].count("-s0ixlpssd3") == 1
    mod._boot_args_edit(cfg, ["-s0ixecfilter"], ["-s0ixlpssd3"])
    ba = cfg["NVRAM"]["Add"][mod.BOOT_GUID]["boot-args"]
    assert "-s0ixlpssd3" not in ba and "-s0ixecfilter" in ba and "-s0ixtpmidle" in ba
    r = run(["usb", "--slot", "lab-s0ix", "--target", "/tmp/flmh-lab-s0ix-test", "--no-inherit", "--dry-run"])
    assert r.returncode == 0 and "-s0ixlpssd3" in r.stdout and "-s0ixecfilter" in r.stdout and "-s0ixtpmidle" in r.stdout
    source = "subsystems/power-s0ix/dist/0.10.0-flmh-d0/S0ixStandby.kext"
    assert slot["ops"][0]["source"] == source
    assert mask in r.stdout and source in r.stdout

def test_lab_s0ix_rejects_old_kext_before_copy() -> None:
    slot = json.loads((REPO / "efi/slots/lab-s0ix.json").read_text())
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        target = root / "usb"
        kext = root / slot["ops"][0]["source"]
        slot["ops"][0]["source"] = str(kext)
        write_slot(root / "slots", "lab-s0ix", slot)
        env = {"FLMH_SLOTS_DIR": str(root / "slots")}
        cmd = ["usb", "--slot", "lab-s0ix", "--target", str(target), "--no-inherit"]
        binary = kext / "Contents/MacOS/S0ixStandby"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"0.10.0\0s0ixl12noclkpm\0s0ixtpmidle")
        r = run(cmd, env)
        assert r.returncode == 2 and "SN740 D0 pre-notify" in r.stderr
        assert not target.exists()
        binary.write_bytes(binary.read_bytes() + b"\0SN740 D0 pre-notify")
        r = run(cmd, env)
        assert r.returncode == 0, r.stderr
        assert (target / slot["ops"][0]["dest"] / "Contents/MacOS/S0ixStandby").read_bytes() == binary.read_bytes()
        cfg = plistlib.loads((target / "EFI/OC/config.plist").read_bytes())
        args = cfg["NVRAM"]["Add"][_load_flmh().BOOT_GUID]["boot-args"].split()
        assert [t for t in args if t.startswith("s0ixltrignore=")] == ["s0ixltrignore=0x02000000"]

def test_lab_hybridcores_slot_dry_run() -> None:
    slot = json.loads((REPO / "efi/slots/lab-hybridcores.json").read_text(encoding="utf-8"))
    assert slot["layer"] == "kernel" and slot["inherit_smbios"] is True
    assert slot["boot_args_add"] == []
    assert slot["ops"][0]["dest"] == "EFI/OC/Kexts/IntelHybridCores.kext"
    r = run(["usb", "--slot", "lab-hybridcores", "--target", "/tmp/flmh-lab-ihc-test", "--no-inherit", "--dry-run"])
    assert r.returncode == 0 and "IntelHybridCores.kext" in r.stdout

def test_deploy_dry_run_plans_snapshot_first() -> None:
    r = run(["deploy", "--slot", "daily-lts", "--dry-run"], env={"FLMH_SNAPSHOT_CMD": "echo SNAPSHOT"})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    snap = next(i for i, l in enumerate(lines) if "SNAPSHOT" in l)
    op = next(i for i, l in enumerate(lines) if "DRY-RUN:" in l and "snapshot" not in l)
    assert snap < op, r.stdout
    assert lines[snap].startswith("DRY-RUN: snapshot")

    for args, error in [(["lab-mixed-refused"], "mixed"), (["daily-lts", "--layer", "userland"], "refusing")]:
        r = run(["deploy", "--slot", *args, "--dry-run"], {"FLMH_SNAPSHOT_CMD": "true"})
        assert r.returncode == 2 and error in r.stderr.lower(), r

def test_deploy_snapshot_gate():
    unchanged = "no new APFS snapshot observed"
    for yes, action, error in [
        (False, "exit 0", "--yes"),
        (True, "exit 3", "snapshot failed"),
        (True, "exit 0", unchanged),
        (True, "echo com.apple.TimeMachine.2026-12-14-100000.local >> list", unchanged),
        (True, "echo NOTE: something happened >> list", unchanged),
        (True, "echo com.apple.TimeMachine.2026-12-14-160000.local >> list", None),
    ]:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = root / "Kext"
            src.mkdir()
            (src / "Info.plist").write_text("x")
            kind = "file" if error else "kext-dir"
            op = dict(kind=kind, layer="kernel", source=str(src / "Info.plist" if error else src), dest="OUT/copied")
            write_slot(root, "lab-test", dict(name="lab-test", layer="kernel", ops=[op]))
            (root / "list").write_text("Snapshots for disk /:\ncom.apple.TimeMachine.2026-12-14-100000.local\n")
            script = root / "snapshot"
            script.write_text('set -e\ncd "$(dirname "$0")"\ntouch ran\n' + action + "\n")
            env = dict(FLMH_SLOTS_DIR=td, FLMH_DEPLOY_ROOT=td, FLMH_SNAPSHOT_CMD=f"sh {script}",
                       FLMH_SNAPSHOT_LIST_CMD=f"cat {root / 'list'}")
            r = run(["deploy", "--slot", "lab-test"] + (["--yes"] if yes else []), env)
            assert (root / "ran").exists() == yes, r.stderr
            dst = root / "OUT/copied"
            if error:
                assert r.returncode == 2 and error in r.stderr and not dst.exists(), (action, r)
            else:
                assert r.returncode == 0 and (dst / "Info.plist").read_text() == "x", r.stderr
                assert "verified new snapshot:" in r.stdout and "PASS: deploy completed" in r.stdout

def test_usb_inherits_smbios():
    repo_cfg = REPO / "efi/reference/OC/config.plist"
    before = repo_cfg.read_bytes()
    for under_efi in (True, False):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            slots = root / "slots"
            write_slot(slots, "lab-inherit", {"name": "lab-inherit", "layer": "kernel",
                                              "inherit_smbios": True, "ops": []})
            esp = make_esp(root, SMBIOS, under_efi)
            identity = esp / ("EFI/OC/config.plist" if under_efi else "OC/config.plist")
            original = identity.read_bytes()
            target = root / "LABUSB"
            r = run(["usb", "--slot", "lab-inherit", "--target", str(target), "--esp", str(esp)],
                    env={"FLMH_SLOTS_DIR": str(slots)})
            assert r.returncode == 0, r.stderr
            out = plistlib.loads((target / "EFI" / "OC" / "config.plist").read_bytes())
            for field, value in SMBIOS["PlatformInfo"]["Generic"].items():
                assert out["PlatformInfo"]["Generic"][field] == value, field
            assert identity.read_bytes() == original
    assert repo_cfg.read_bytes() == before, "repository config must stay untouched"

def test_usb_missing_identity_preserves_existing_target() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cfg = root / "LAB/EFI/OC/config.plist"
        cfg.parent.mkdir(parents=True)
        cfg.write_bytes(b"existing config")
        r = run(["usb", "--slot", "lab-security-tighten", "--target", str(root / "LAB"),
                 "--esp", str(root / "missing")])
        assert r.returncode == 2 and "config.plist not found" in r.stderr
        assert cfg.read_bytes() == b"existing config"

def test_usb_payload():
    for missing in (True, False):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            target, src = root / "LABUSB", root / "Fake.kext"
            dest = "EFI/OC/Kexts/Fake.kext"
            if not missing:
                (src / "Contents").mkdir(parents=True)
                (src / "Contents/Info.plist").write_text("payload")
            op = dict(kind="kext-dir", layer="kernel", source=str(src), dest=dest)
            write_slot(root, "lab-ops", dict(name="lab-ops", layer="kernel", marker=True, ops=[op]))
            r = run(["usb", "--slot", "lab-ops", "--target", str(target), "--no-inherit"], {"FLMH_SLOTS_DIR": td})
            if missing:
                assert r.returncode == 2 and "source missing" in r.stderr
                assert "PASS: usb slot staged" not in r.stdout and not target.exists()
            else:
                assert r.returncode == 0 and "PASS: usb slot staged" in r.stdout, r.stderr
                assert (target / dest / "Contents/Info.plist").read_text() == "payload"
                assert (target / "FLMH-SLOT").read_text().strip() == "lab-ops"

def test_usb_dry_run_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "LABUSB"
        r = run(["usb", "--slot", "lab-wireless", "--target", str(target), "--dry-run"])
        assert r.returncode == 0, r.stderr
        assert not target.exists()

    for target, error in [(REPO / "efi/lab-tmp", "inside the repository"), ("/Volumes/OC_ESP/EFI/OC/LAB", "OC_ESP")]:
        r = run(["usb", "--slot", "lab-graphics", "--target", str(target), "--dry-run"])
        assert r.returncode == 2 and error in r.stderr

def test_usb_refuses_esp_target_overlap() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        esp = make_esp(root, SMBIOS, under_efi=True)
        target = esp / "EFI" / "OC" / "LAB"
        r = run(["usb", "--slot", "lab-graphics", "--target", str(target), "--esp", str(esp), "--dry-run"])
        assert r.returncode == 2 and ("overlap" in r.stderr or "OC_ESP" in r.stderr)

def test_usb_refuses_protected_paths():
    for target in ("/Library/Extensions", "/LIBRARY/Extensions", str(REPO).upper() + "/out-usb"):
        r = run(["usb", "--slot", "lab-graphics", "--target", target, "--dry-run"])
        assert r.returncode == 2, (target, r)

def test_usb_refuses_casefolded_esp():
    with tempfile.TemporaryDirectory() as td:
        esp = pathlib.Path(td) / "SourceESP"
        esp.mkdir()
        target = esp.with_name("sourceesp") / "out-usb"
        r = run(["usb", "--slot", "lab-graphics", "--esp", str(esp), "--target", str(target), "--dry-run"])
        assert r.returncode == 2, r

def test_usb_refuses_protected_volumes():
    with tempfile.TemporaryDirectory() as td:
        stub = pathlib.Path(td) / "diskutil"
        stub.write_text('#!/bin/sh\ncd "$(dirname "$0")" || exit 1\ntouch called\ncat info.plist\n')
        stub.chmod(0o700)
        called = stub.with_name("called")
        for info in (dict(Internal=True, TotalSize=209715200), dict(VolumeName="OC_ESP"), dict(DeviceIdentifier="disk0s1")):
            stub.with_name("info.plist").write_bytes(plistlib.dumps(info))
            r = run(["usb", "--slot", "lab-graphics", "--target", "/Volumes/FakeVol/sub", "--dry-run"],
                    {"FLMH_DISKUTIL_CMD": str(stub)})
            assert r.returncode == 2 and called.is_file(), (info, r)
            called.unlink()

def test_slot_output_preserves_boot_guards():
    cli = _load_flmh()
    ref = REPO / "efi/reference/OC/config.plist"
    from check_invariants import PUBLIC_ZERO_SMBIOS
    for slot in (REPO / "efi/slots").glob("*.json"):
        data = json.loads(slot.read_text())
        if slot.name == "lab-mixed-refused.json":
            continue
        cfg = plistlib.loads(cli._configure_usb(ref, data, None, []))
        assert cfg["NVRAM"]["WriteFlash"] is False, slot
        for field, zero in PUBLIC_ZERO_SMBIOS.items():
            assert cfg["PlatformInfo"]["Generic"][field] == zero, (slot, field)
        assert not any(k["Enabled"] and k["BundlePath"] == "IntelSpeedShiftEPP.kext"
                       for k in cfg["Kernel"]["Add"]), slot


def test_slot_file_is_valid_and_single_layer() -> None:
    for p in sorted((REPO / "efi" / "slots").glob("*.json")):
        data = json.loads(p.read_text())
        layers = {op.get("layer", data["layer"]) for op in data.get("ops", [])}
        if p.name == "lab-mixed-refused.json":
            assert len(layers) == 2
        else:
            assert len(layers) <= 1, p

def test_daily_lts_slot_sources_exist_and_avoid_auxkc_to_esp() -> None:
    slot = json.loads((REPO / "efi/slots/daily-lts.json").read_text(encoding="utf-8"))
    assert slot["ops"], "daily-lts must define at least one op"
    for op in slot["ops"]:
        src = REPO / op["source"]
        assert src.exists(), f"daily-lts op source missing in repo: {op['source']}"
        assert "Library/Extensions" not in op["source"], "must never copy AuxKC /Library/Extensions into OC_ESP"

def test_security_slot_preserves_reference_plist():
    ref = REPO / "efi/reference/OC/config.plist"
    before = ref.read_bytes()
    name = "lab-security-tighten"
    overrides = json.loads((REPO / f"efi/slots/{name}.json").read_text())["plist_overrides"]
    assert len(overrides) == 3
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / name
        r = run(["usb", "--slot", name, "--target", str(target), "--no-inherit"])
        assert r.returncode == 0, r.stderr
        cfg = plistlib.loads((target / "EFI/OC/config.plist").read_bytes())
        assert cfg["NVRAM"]["Add"][_load_flmh().BOOT_GUID]["csr-active-config"] == bytes.fromhex("43020000")
        assert cfg["Booter"]["Quirks"]["ForceExitBootServices"] is False
        assert cfg["PlatformInfo"]["Generic"]["AdviseFeatures"] is True
    assert ref.read_bytes() == before

if __name__ == "__main__":
    run_cases(globals())
