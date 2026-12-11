#!/usr/bin/env python3
"""Offline tests for the ./flmh CLI (dry-run, mixed-layer refusal, snapshot order, USB SMBIOS isolation)."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
FLMH = REPO / "flmh"


def run(args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    e = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, str(FLMH), *args], capture_output=True, text=True, env=e, cwd=str(REPO))


def test_help() -> None:
    r = run(["--help"])
    assert r.returncode == 0 and "deploy" in r.stdout and "usb" in r.stdout


def test_deploy_dry_run_plans_snapshot_first() -> None:
    r = run(["deploy", "--slot", "daily-lts", "--dry-run"], env={"FLMH_SNAPSHOT_CMD": "echo SNAPSHOT"})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    snap = next(i for i, l in enumerate(lines) if "SNAPSHOT" in l)
    op = next(i for i, l in enumerate(lines) if "kext-dir" in l)
    assert snap < op, r.stdout
    assert lines[snap].startswith("DRY-RUN: echo SNAPSHOT")


def test_deploy_refuses_mixed_layer_slot() -> None:
    r = run(["deploy", "--slot", "lab-mixed-refused", "--dry-run"], env={"FLMH_SNAPSHOT_CMD": "true"})
    assert r.returncode == 2 and "mixed" in r.stderr.lower(), r.stdout + r.stderr


def test_deploy_refuses_layer_mismatch() -> None:
    r = run(["deploy", "--slot", "daily-lts", "--layer", "userland", "--dry-run"],
            env={"FLMH_SNAPSHOT_CMD": "true"})
    assert r.returncode == 2 and "refusing" in r.stderr.lower()


def test_deploy_without_yes_refuses_to_write() -> None:
    r = run(["deploy", "--slot", "daily-lts"], env={"FLMH_SNAPSHOT_CMD": "echo SNAP"})
    assert r.returncode == 2 and "--yes" in r.stderr


def test_usb_inherits_smbios_into_target_only() -> None:
    repo_cfg = REPO / "efi" / "reference" / "OC" / "config.plist"
    before = hashlib.sha256(repo_cfg.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        esp = root / "OC_ESP"
        (esp / "OC").mkdir(parents=True)
        cfg = {"PlatformInfo": {"Generic": {"SystemProductName": "MacBookPro16,1",
                                             "SystemSerialNumber": "C02TEST0001",
                                             "MLB": "MLBTEST0001",
                                             "SystemUUID": "11111111-2222-3333-4444-555555555555",
                                             "ROM": b"\x01\x02\x03\x04\x05\x06"}}}
        (esp / "OC" / "config.plist").write_bytes(plistlib.dumps(cfg))
        target = root / "LABUSB"
        r = run(["usb", "--slot", "lab-graphics", "--target", str(target), "--esp", str(esp)])
        assert r.returncode == 0, r.stderr
        out = plistlib.loads((target / "EFI" / "OC" / "config.plist").read_bytes())
        generic = out["PlatformInfo"]["Generic"]
        assert generic["SystemSerialNumber"] == "C02TEST0001"
        assert generic["MLB"] == "MLBTEST0001"
        assert (target / "FLMH-SLOT").read_text().strip() == "lab-graphics"
        assert not (target / ".." / "repo").exists()
    assert hashlib.sha256(repo_cfg.read_bytes()).hexdigest() == before, "repository config must stay untouched"


def test_usb_dry_run_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "LABUSB"
        r = run(["usb", "--slot", "lab-wireless", "--target", str(target), "--dry-run"])
        assert r.returncode == 0, r.stderr
        assert not target.exists()


def test_usb_refuses_target_inside_repo() -> None:
    r = run(["usb", "--slot", "lab-graphics", "--target", str(REPO / "efi" / "lab-tmp"), "--dry-run"])
    assert r.returncode == 2 and "inside the repository" in r.stderr


def test_slot_file_is_valid_and_single_layer() -> None:
    for p in sorted((REPO / "efi" / "slots").glob("*.json")):
        data = json.loads(p.read_text())
        layers = {op.get("layer", data["layer"]) for op in data.get("ops", [])}
        if p.name == "lab-mixed-refused.json":
            assert len(layers) == 2
        else:
            assert len(layers) <= 1, p


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"PASS: {t.__name__}")
    print(f"PASS: flmh ({len(tests)} tests)")
