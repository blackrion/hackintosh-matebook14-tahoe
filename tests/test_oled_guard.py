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
    good = """Battery Power:
 hibernatemode        0
 SleepDisabled        1
 displaysleep         2
 sleep                0
AC Power:
 hibernatemode        0
 disablesleep         1
 displaysleep         2
 sleep                0
"""
    parsed = oled_guard.parse_pmset(good)
    assert set(parsed) == {"Battery Power", "AC Power"}
    assert parsed["Battery Power"]["disablesleep"] == 1
    assert parsed["AC Power"]["disablesleep"] == 1
    assert oled_guard.validate(policy, parsed) == []

    bad = """Battery Power:
 hibernatemode        3
 SleepDisabled        0
 displaysleep         0
 sleep                10
AC Power:
 hibernatemode        0
 disablesleep         1
 displaysleep         2
 sleep                0
"""
    errors = oled_guard.validate(policy, oled_guard.parse_pmset(bad))
    assert any(e.startswith("[Battery Power]") and "hibernatemode" in e for e in errors)
    assert any(e.startswith("[Battery Power]") and "disablesleep" in e for e in errors)
    assert any(e.startswith("[Battery Power]") and "displaysleep" in e for e in errors)
    assert any(e.startswith("[Battery Power]") and "sleep must be 0" in e for e in errors)
    assert not any(e.startswith("[AC Power]") for e in errors), "AC section must be validated independently"
    return "PASS: longevity validator keeps Battery/AC sections separate and rejects bad values per section"


def test_missing_sleep_fails_closed() -> str:
    policy = oled_guard.load_policy()
    text = "AC Power:\n hibernatemode 0\n disablesleep 1\n displaysleep 2\n"
    errors = oled_guard.validate(policy, oled_guard.parse_pmset(text))
    assert any("sleep is missing" in e for e in errors)
    return "PASS: a pmset snapshot without an explicit sleep field fails closed"


def test_system_wide_sleepdisabled_propagates() -> str:
    policy = oled_guard.load_policy()
    live_shape = """System-wide power settings:
 SleepDisabled\t\t1
Battery Power:
 hibernatemode        0
 displaysleep         2
 sleep                0
AC Power:
 hibernatemode        0
 displaysleep         10
 sleep                0
"""
    parsed = oled_guard.parse_pmset(live_shape)
    assert parsed["Battery Power"]["disablesleep"] == 1
    assert parsed["AC Power"]["disablesleep"] == 1
    assert oled_guard.validate(policy, parsed) == []
    return "PASS: system-wide SleepDisabled applies cleanly to both Battery and AC sections"


def main() -> int:
    print(test_policy_and_plan())
    print(test_validate_good_and_bad())
    print(test_missing_sleep_fails_closed())
    print(test_system_wide_sleepdisabled_propagates())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
