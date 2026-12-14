#!/usr/bin/env python3
"""Offline tests for the ./flmh CLI (dry-run, mixed-layer refusal, snapshot order, USB SMBIOS isolation)."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import plistlib
import stat
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
FLMH = REPO / "flmh"


def run(args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    e = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, str(FLMH), *args], capture_output=True, text=True, env=e, cwd=str(REPO))


def write_slot(dirpath: pathlib.Path, name: str, data: dict) -> pathlib.Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / f"{name}.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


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
    assert r.returncode == 0 and "deploy" in r.stdout and "usb" in r.stdout and "foz" in r.stdout and "golden" in r.stdout and "longevity" in r.stdout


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
        assert r.returncode != 0 and "SN740 D0 pre-notify" in r.stderr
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


def test_foz_subcommands_are_reachable() -> None:
    r = run(["foz", "--help"])
    assert r.returncode == 0 and "bake" in r.stdout and "verify" in r.stdout and "plan" in r.stdout


def test_deploy_dry_run_plans_snapshot_first() -> None:
    r = run(["deploy", "--slot", "daily-lts", "--dry-run"], env={"FLMH_SNAPSHOT_CMD": "echo SNAPSHOT"})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    snap = next(i for i, l in enumerate(lines) if "SNAPSHOT" in l)
    op = next(i for i, l in enumerate(lines) if "DRY-RUN:" in l and "snapshot" not in l)
    assert snap < op, r.stdout
    assert lines[snap].startswith("DRY-RUN: snapshot")


def test_deploy_refuses_mixed_layer_slot() -> None:
    r = run(["deploy", "--slot", "lab-mixed-refused", "--dry-run"], env={"FLMH_SNAPSHOT_CMD": "true"})
    assert r.returncode == 2 and "mixed" in r.stderr.lower(), r.stdout + r.stderr


def test_deploy_refuses_layer_mismatch() -> None:
    r = run(["deploy", "--slot", "daily-lts", "--layer", "userland", "--dry-run"],
            env={"FLMH_SNAPSHOT_CMD": "true"})
    assert r.returncode == 2 and "refusing" in r.stderr.lower()


def test_deploy_without_yes_does_not_run_snapshot() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        marker = root / "snapshot-ran"
        snap = root / "snap.sh"
        snap.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        snap.chmod(snap.stat().st_mode | stat.S_IEXEC)
        r = run(["deploy", "--slot", "daily-lts"], env={"FLMH_SNAPSHOT_CMD": str(snap)})
        assert r.returncode == 2 and "--yes" in r.stderr
        assert not marker.exists(), "snapshot must not run when --yes is missing"


def test_deploy_snapshot_failure_aborts_before_ops() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        src = root / "srcfile"
        src.write_text("x", encoding="utf-8")
        write_slot(slots, "lab-test", {"name": "lab-test", "layer": "kernel", "ops": [
            {"kind": "file", "layer": "kernel", "source": str(src), "dest": "OUT/copied"}]})
        fail = root / "fail.sh"
        fail.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        fail.chmod(fail.stat().st_mode | stat.S_IEXEC)
        snap_list = root / "list.sh"
        snap_list.write_text("#!/bin/sh\necho com.apple.TimeMachine.2026-12-14-100000.local\n", encoding="utf-8")
        snap_list.chmod(snap_list.stat().st_mode | stat.S_IEXEC)
        r = run(["deploy", "--slot", "lab-test", "--yes"],
                env={"FLMH_SLOTS_DIR": str(slots), "FLMH_DEPLOY_ROOT": str(root),
                     "FLMH_SNAPSHOT_CMD": str(fail), "FLMH_SNAPSHOT_LIST_CMD": str(snap_list)})
        assert r.returncode == 2 and "snapshot failed" in r.stderr
        assert not (root / "OUT" / "copied").exists(), "no op may run after a failed snapshot"


def test_deploy_aborts_when_snapshot_not_created() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        src = root / "srcfile"
        src.write_text("x", encoding="utf-8")
        write_slot(slots, "lab-test", {"name": "lab-test", "layer": "kernel", "ops": [
            {"kind": "file", "layer": "kernel", "source": str(src), "dest": "OUT/copied"}]})
        noop_snap = root / "noop.sh"
        noop_snap.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        noop_snap.chmod(noop_snap.stat().st_mode | stat.S_IEXEC)
        snap_list = root / "list.sh"
        snap_list.write_text("#!/bin/sh\necho com.apple.TimeMachine.2026-12-14-100000.local\n", encoding="utf-8")
        snap_list.chmod(snap_list.stat().st_mode | stat.S_IEXEC)
        r = run(["deploy", "--slot", "lab-test", "--yes"],
                env={"FLMH_SLOTS_DIR": str(slots), "FLMH_DEPLOY_ROOT": str(root),
                     "FLMH_SNAPSHOT_CMD": str(noop_snap), "FLMH_SNAPSHOT_LIST_CMD": str(snap_list)})
        assert r.returncode == 2 and "no new APFS snapshot observed" in r.stderr
        assert not (root / "OUT" / "copied").exists(), "no op may run when snapshot list did not grow"

        # Output changes with non-snapshot noise must still be rejected.
        snaps_file = root / "noisy.txt"
        snaps_file.write_text("Snapshots for disk /:\ncom.apple.TimeMachine.2026-12-14-100000.local\n", encoding="utf-8")
        noisy_snap = root / "noisy_snap.sh"
        noisy_snap.write_text(f"#!/bin/sh\necho 'NOTE: something happened' >> '{snaps_file}'\n", encoding="utf-8")
        noisy_snap.chmod(noisy_snap.stat().st_mode | stat.S_IEXEC)
        noisy_list = root / "noisy_list.sh"
        noisy_list.write_text(f"#!/bin/sh\ncat '{snaps_file}'\n", encoding="utf-8")
        noisy_list.chmod(noisy_list.stat().st_mode | stat.S_IEXEC)
        r = run(["deploy", "--slot", "lab-test", "--yes"],
                env={"FLMH_SLOTS_DIR": str(slots), "FLMH_DEPLOY_ROOT": str(root),
                     "FLMH_SNAPSHOT_CMD": str(noisy_snap), "FLMH_SNAPSHOT_LIST_CMD": str(noisy_list)})
        assert r.returncode == 2 and "no new APFS snapshot observed" in r.stderr
        assert not (root / "OUT" / "copied").exists(), "non-snapshot output noise must never pass verification"


def test_deploy_executes_ops_with_yes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        srcdir = root / "src" / "Kext"
        srcdir.mkdir(parents=True)
        (srcdir / "Info.plist").write_text("x", encoding="utf-8")
        write_slot(slots, "lab-test", {"name": "lab-test", "layer": "kernel", "ops": [
            {"kind": "kext-dir", "layer": "kernel", "source": str(root / "src" / "Kext"), "dest": "OUT/Kext"}]})
        snaps_file = root / "snaps.txt"
        snaps_file.write_text("com.apple.TimeMachine.2026-12-14-100000.local\n", encoding="utf-8")
        snap = root / "snap.sh"
        snap.write_text(f"#!/bin/sh\necho com.apple.TimeMachine.2026-12-14-160000.local >> '{snaps_file}'\n", encoding="utf-8")
        snap.chmod(snap.stat().st_mode | stat.S_IEXEC)
        snap_list = root / "list.sh"
        snap_list.write_text(f"#!/bin/sh\ncat '{snaps_file}'\n", encoding="utf-8")
        snap_list.chmod(snap_list.stat().st_mode | stat.S_IEXEC)
        r = run(["deploy", "--slot", "lab-test", "--yes"],
                env={"FLMH_SLOTS_DIR": str(slots), "FLMH_DEPLOY_ROOT": str(root),
                     "FLMH_SNAPSHOT_CMD": str(snap), "FLMH_SNAPSHOT_LIST_CMD": str(snap_list)})
        assert r.returncode == 0, r.stderr
        assert (root / "OUT" / "Kext" / "Info.plist").is_file()
        assert "verified new snapshot:" in r.stdout
        assert "PASS: deploy completed" in r.stdout


def test_usb_inherits_smbios_from_efi_oc_layout() -> None:
    repo_cfg = REPO / "efi" / "reference" / "OC" / "config.plist"
    before = hashlib.sha256(repo_cfg.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        write_slot(slots, "lab-inherit", {"name": "lab-inherit", "layer": "kernel",
                                          "inherit_smbios": True, "ops": []})
        esp = make_esp(root, SMBIOS, under_efi=True)
        target = root / "LABUSB"
        r = run(["usb", "--slot", "lab-inherit", "--target", str(target), "--esp", str(esp)],
                env={"FLMH_SLOTS_DIR": str(slots)})
        assert r.returncode == 0, r.stderr
        out = plistlib.loads((target / "EFI" / "OC" / "config.plist").read_bytes())
        assert out["PlatformInfo"]["Generic"]["SystemSerialNumber"] == "C02TEST0001"
        assert out["PlatformInfo"]["Generic"]["MLB"] == "MLBTEST0001"
    assert hashlib.sha256(repo_cfg.read_bytes()).hexdigest() == before, "repository config must stay untouched"


def test_usb_missing_identity_preserves_existing_target() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cfg = root / "LAB/EFI/OC/config.plist"
        cfg.parent.mkdir(parents=True)
        cfg.write_bytes(b"existing config")
        r = run(["usb", "--slot", "lab-sec-advise", "--target", str(root / "LAB"),
                 "--esp", str(root / "missing")])
        assert r.returncode == 2 and "config.plist not found" in r.stderr
        assert cfg.read_bytes() == b"existing config"


def test_usb_inherits_smbios_from_oc_layout() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        write_slot(slots, "lab-inherit", {"name": "lab-inherit", "layer": "kernel",
                                          "inherit_smbios": True, "ops": []})
        esp = make_esp(root, SMBIOS, under_efi=False)  # --esp points at volume root with OC/ directly
        target = root / "LABUSB"
        r = run(["usb", "--slot", "lab-inherit", "--target", str(target), "--esp", str(esp)],
                env={"FLMH_SLOTS_DIR": str(slots)})
        assert r.returncode == 0, r.stderr
        out = plistlib.loads((target / "EFI" / "OC" / "config.plist").read_bytes())
        assert out["PlatformInfo"]["Generic"]["SystemSerialNumber"] == "C02TEST0001"


def test_usb_applies_slot_ops_and_marker() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        src = root / "payload" / "Fake.kext"
        src.mkdir(parents=True)
        (src / "Contents").mkdir()
        (src / "Contents" / "Info.plist").write_text("payload", encoding="utf-8")
        write_slot(slots, "lab-ops", {"name": "lab-ops", "layer": "kernel", "marker": True,
                                      "ops": [{"kind": "kext-dir", "layer": "kernel",
                                               "source": str(src), "dest": "EFI/OC/Kexts/Fake.kext"}]})
        target = root / "LABUSB"
        r = run(["usb", "--slot", "lab-ops", "--target", str(target), "--no-inherit"],
                env={"FLMH_SLOTS_DIR": str(slots)})
        assert r.returncode == 0, r.stderr
        assert (target / "EFI" / "OC" / "Kexts" / "Fake.kext" / "Contents" / "Info.plist").read_text() == "payload"
        assert (target / "FLMH-SLOT").read_text().strip() == "lab-ops"
        assert "PASS: usb slot staged" in r.stdout


def test_usb_missing_op_source_fails_without_pass() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        slots = root / "slots"
        write_slot(slots, "lab-bad", {"name": "lab-bad", "layer": "kernel", "ops": [
            {"kind": "kext-dir", "layer": "kernel", "source": str(root / "nope"), "dest": "EFI/OC/Kexts/Nope.kext"}]})
        target = root / "LABUSB"
        r = run(["usb", "--slot", "lab-bad", "--target", str(target), "--no-inherit"],
                env={"FLMH_SLOTS_DIR": str(slots)})
        assert r.returncode == 2 and "source missing" in r.stderr
        assert "PASS: usb slot staged" not in r.stdout
        assert not target.exists(), "a missing payload must fail before copying the EFI template"


def test_usb_dry_run_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "LABUSB"
        r = run(["usb", "--slot", "lab-wireless", "--target", str(target), "--dry-run"])
        assert r.returncode == 0, r.stderr
        assert not target.exists()


def test_usb_refuses_target_inside_repo() -> None:
    r = run(["usb", "--slot", "lab-graphics", "--target", str(REPO / "efi" / "lab-tmp"), "--dry-run"])
    assert r.returncode == 2 and "inside the repository" in r.stderr


def test_usb_refuses_target_inside_internal_oc_esp() -> None:
    r = run(["usb", "--slot", "lab-graphics", "--target", "/Volumes/OC_ESP/EFI/OC/LAB", "--dry-run"])
    assert r.returncode == 2 and "OC_ESP" in r.stderr


def test_usb_refuses_esp_target_overlap() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        esp = make_esp(root, SMBIOS, under_efi=True)
        target = esp / "EFI" / "OC" / "LAB"
        r = run(["usb", "--slot", "lab-graphics", "--target", str(target), "--esp", str(esp), "--dry-run"])
        assert r.returncode == 2 and ("overlap" in r.stderr or "OC_ESP" in r.stderr)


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


def test_single_variable_security_slots_preserve_reference_plist() -> None:
    ref = REPO / "efi/reference/OC/config.plist"
    before = ref.read_bytes()
    cases = {
        "lab-sec-csr": ("NVRAM/Add/7C436110-AB2A-4BBB-A880-FE41995C9F82/csr-active-config", bytes.fromhex("43020000")),
        "lab-sec-exitbs": ("Booter/Quirks/ForceExitBootServices", False),
        "lab-sec-advise": ("PlatformInfo/Generic/AdviseFeatures", True),
    }
    with tempfile.TemporaryDirectory() as td:
        for name, (path, want) in cases.items():
            d = json.loads((REPO / "efi/slots" / f"{name}.json").read_text(encoding="utf-8"))
            assert len(d["plist_overrides"]) == 1, f"{name} must change exactly one switch"
            target = pathlib.Path(td) / name
            r = run(["usb", "--slot", name, "--target", str(target), "--no-inherit"])
            assert r.returncode == 0, r.stderr
            cfg = plistlib.loads((target / "EFI/OC/config.plist").read_bytes())
            node = cfg
            for key in path.split("/"):
                node = node[key]
            assert node == want
    assert ref.read_bytes() == before, "reference plist must stay byte-identical"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"PASS: {t.__name__}")
    print(f"PASS: flmh ({len(tests)} tests)")
