#!/usr/bin/env python3
"""Offline OLED/SSD longevity policy: hibernatemode 0, independent displaysleep 0% blank and SDR cap."""
from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "display-kms"))

import oled_guard  # noqa: E402


def test_policy_and_plan() -> str:
    policy = oled_guard.load_policy()
    assert policy["power"]["hibernatemode"] == 0
    assert policy["power"]["disablesleep"] == 1
    assert policy["power"]["dpcd_blank_percent"] == 0
    lines = oled_guard.plan(policy)
    assert any("hibernatemode 0" in l for l in lines)
    assert any("disablesleep 1" in l for l in lines)
    assert any("displaysleep 2" in l for l in lines)
    assert any("0% backlight" in l for l in lines)
    assert any("sustained SDR cap" in l for l in lines)
    return "PASS: longevity plan keeps hibernatemode 0, disablesleep 1 and an independent 0% DPCD blank"


def test_validate_good_and_bad() -> str:
    policy = oled_guard.load_policy()
    good = " hibernatemode        0\n disablesleep         1\n displaysleep         2\n sleep                0\n"
    assert oled_guard.validate(policy, oled_guard.parse_pmset(good)) == []
    bad = " hibernatemode        3\n disablesleep         0\n displaysleep         0\n sleep                10\n"
    errors = oled_guard.validate(policy, oled_guard.parse_pmset(bad))
    assert any("hibernatemode" in e for e in errors)
    assert any("disablesleep" in e for e in errors)
    assert any("displaysleep" in e for e in errors)
    return "PASS: longevity validator rejects hibernatemode 3, disablesleep 0 and a disabled displaysleep timer"


def main() -> int:
    print(test_policy_and_plan())
    print(test_validate_good_and_bad())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
