#!/usr/bin/env python3
"""Huawei WMI/EC battery-threshold plan and VirtualSMC sensor mapping, offline against the repo DSDT."""
from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "platform-ec"))

import huawei_wmi  # noqa: E402

DSDT = REPO / "subsystems/acpi/artifacts/dump/DSDT.aml"


def test_dsdt_markers_and_plan() -> str:
    policy = huawei_wmi.load_policy()
    markers = huawei_wmi.inspect_dsdt(DSDT)
    assert all(markers.values())
    assert huawei_wmi.validate(policy, markers) == []
    lines = huawei_wmi.plan(policy)
    assert any("battery threshold: 80%" in l for l in lines)
    assert any("ECCD(2, 178, 1, WBUF, 80)" in l for l in lines)
    assert any("_SB.WMI1" in l for l in lines)
    assert any("TC0P <- TMP1" in l for l in lines)
    assert any("F0Ac <- FAN1" in l for l in lines)
    return "PASS: DSDT exposes BAT0/ECCD/WMI1/TMP1/FAN1 and the 80% charge + VirtualSMC plan is complete"


def test_limit_rewrites_eccd_argument() -> str:
    import io
    from contextlib import redirect_stdout
    policy = huawei_wmi.load_policy()
    policy["battery"]["charge_limit_percent"] = 90
    lines = huawei_wmi.plan(policy)
    assert any("ECCD(2, 178, 1, WBUF, 90)" in l for l in lines)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert huawei_wmi.main(["--limit", "85"]) == 0
    assert "ECCD(2, 178, 1, WBUF, 85)" in buf.getvalue()
    return "PASS: --limit rewrites the ECCD threshold argument so the plan matches the requested 85/90%"


def test_validation_rejects_bad_limit_and_mapping() -> str:
    policy = huawei_wmi.load_policy()
    markers = huawei_wmi.inspect_dsdt(DSDT)
    bad = dict(policy)
    bad["battery"] = dict(policy["battery"], charge_limit_percent=20)
    bad["smc_sensors"] = list(policy["smc_sensors"]) + [{"smc_key": "TC0P", "source": "TMP1", "unit": "rpm", "description": "dup"}]
    errors = huawei_wmi.validate(bad, markers)
    assert any("charge_limit_percent" in e for e in errors)
    assert any("duplicate VirtualSMC key" in e for e in errors)
    return "PASS: platform EC validator rejects a 20% limit and duplicate VirtualSMC keys"


def test_missing_dsdt_marker_fails_closed() -> str:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        fake = pathlib.Path(td) / "DSDT.aml"
        fake.write_bytes(b"not an AML with the vendor markers")
        try:
            huawei_wmi.inspect_dsdt(fake)
        except huawei_wmi.PlatformEcError as exc:
            assert "BAT0" in str(exc)
        else:
            raise AssertionError("a DSDT without BAT0/ECCD must fail closed")
    return "PASS: platform EC planner fails closed when the DSDT has no Huawei battery markers"


def main() -> int:
    print(test_dsdt_markers_and_plan())
    print(test_limit_rewrites_eccd_argument())
    print(test_validation_rejects_bad_limit_and_mapping())
    print(test_missing_dsdt_marker_fails_closed())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
