#!/usr/bin/env python3
"""Unit and CLI tests for platform/tools/sleep_evidence.py (positive, negative, redaction, time)."""
from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
SCRIPT = REPO / "platform/tools/sleep_evidence.py"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402
import sleep_evidence  # noqa: E402

DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
TIME_RE = re.compile(r"\b\d{2}:\d{2}:\d{2}\b")
UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")


def _run_cli(text: str, extra_args: list[str] | None = None) -> tuple[int, str, str]:
    cmd = [sys.executable, str(SCRIPT), *(extra_args or [])]
    proc = subprocess.run(cmd, input=text, cwd=REPO, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _parse_cli_json(text: str) -> tuple[int, dict, str, str]:
    rc, out, err = _run_cli(text)
    data = json.loads(out)
    return rc, data, out, err


def test_cli_positive_samples() -> None:
    log = "\n".join([
        "Time stamp                Domain              \tMessage                                            \tDuration  \tDelay",
        "==========                ======              \t=======                                            \t========  \t=====",
        "UUID: 11111111-2222-3333-4444-555555555555",
        "2026-12-14 00:00:00 +0800 Sleep               \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%) 1800 secs",
        "2026-12-14 00:20:00 +0800 Wake Requests       \t[*process=powerd request=Maintenance deltaSecs=3600]",
        "2026-12-14 00:30:00 +0800 DarkWake            \tDarkWake from Deep Idle [CDNP] : due to EC.RTC/Maintenance Using BATT (Charge:89%) 30 secs",
        "2026-12-14 01:00:00 +0800 Wake Details        \tDriverReason: synthetic",
        "2026-12-14 02:00:00 +0800 Wake                \tWake from Deep Idle [CDNVA] : due to EC.LidOpen/Lid Open Using BATT (Charge:86%)",
        "2026-12-14 03:00:00 +0800 Assertions          \tPID 100(powerd) Created UserIsActive",
        "2026-12-14 04:00:00 +0800 Sleep               \tEntering Sleep state due to 'Idle Sleep': Using BATT (Charge:86%)",
        "2026-12-14 05:00:00 +0800 Wake                \tDarkWake to Full Wake from Deep Idle [CDNVA] : due to HID Activity Using Batt (Charge:85%)",
        "2026-12-14 06:00:00 +0800 Sleep Entering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:85%)",
        "2026-12-14 06:30:00 +0800 Wake Wake from Deep Idle: Using Batt (Charge:85%)",
        "Total Sleep/Wakes since boot at 2026-12-13 20:00:00 +0800 :3",
    ]) + "\n"

    rc, data, _, err = _parse_cli_json(log)
    assert rc == 0 and err == "", (rc, err, data)
    assert data["status"] == "measured_unverified"
    assert data["pass_verdict"] is None
    assert data["hardware_verified"] is False
    assert data["counts"]["valid_sessions"] == 3
    assert data["counts"]["rejected_sessions"] == 0
    assert data["counts"]["dark_wake_events"] == 1
    assert all(v == 0 for v in data["rejected_categories"].values()), data["rejected_categories"]

    assert data["sessions"] == [
        {"duration_seconds": 7200, "dark_wake_count": 1, "battery_drain_pct": 4, "drain_pct_per_hour": 2.0},
        {"duration_seconds": 3600, "dark_wake_count": 0, "battery_drain_pct": 1, "drain_pct_per_hour": 1.0},
        {"duration_seconds": 1800, "dark_wake_count": 0, "battery_drain_pct": 0, "drain_pct_per_hour": 0.0},
    ]
    assert data["summary"] == {
        "total_duration_seconds": 12600,
        "total_dark_wake_count": 1,
        "total_battery_drain_pct": 5,
        "weighted_drain_pct_per_hour": round(5 / (12600 / 3600.0), 4),
    }

    lim = data["limitations"]
    assert lim["auto_pass_allowed"] is False
    assert set(lim["does_not_prove"]) == {
        "pc10_residency",
        "slp_s0_residency",
        "post_wake_usability",
        "overnight_stability",
    }
    for token in ("PC10", "SLP_S0", "automatic pass"):
        assert token in lim["note"], lim["note"]


def test_cli_negative_cases() -> None:
    cases: tuple[tuple[str, str, str], ...] = (
        ("empty", "", ""),
        (
            "non_full_wake_only",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep         \tEntering Sleep state: Using Batt (Charge:90%)",
                "2026-12-14 00:15:00 +0800 Wake Requests \t[*process=powerd request=Maintenance]",
                "2026-12-14 00:20:00 +0800 Wake Requests [*process=mDNSResponder request=Maintenance]",
                "2026-12-14 00:30:00 +0800 DarkWake      \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:45:00 +0800 Notification  \tWake completed Using BATT (Charge:88%)",
            ]),
            "missing_wake",
        ),
        (
            "cross_reboot_start",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 Start \tpowerd process is started",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using BATT (Charge:88%)",
            ]),
            "cross_reboot",
        ),
        (
            "cross_reboot_failure",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep   \tEntering Sleep state: Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 Failure \tSleep/Wake failure in EFI",
                "2026-12-14 01:00:00 +0800 Wake    \tWake from Deep Idle: Using BATT (Charge:88%)",
            ]),
            "cross_reboot",
        ),
        (
            "duplicate_sleep",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:90%)",
                "2026-12-14 01:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:89%)",
                "2026-12-14 02:00:00 +0800 Wake  \tWake from Deep Idle: Using BATT (Charge:88%)",
            ]),
            "duplicate_sleep",
        ),
        (
            "missing_charge",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "missing_battery_data",
        ),
        (
            "missing_power_source",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: (Charge:90%)",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "missing_battery_data",
        ),
        (
            "ac_power_session",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using AC (Charge:80%)",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using AC (Charge:80%)",
            ]),
            "ac_power",
        ),
        (
            "mid_sleep_ac_darkwake",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using AC (Charge:80%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:79%)",
            ]),
            "ac_power",
        ),
        (
            "mid_sleep_ac_notification",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep        \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 00:25:00 +0800 Notification \tPower source switched Using AC (Charge:80%)",
                "2026-12-14 01:00:00 +0800 Wake         \tWake from Deep Idle: Using Batt (Charge:79%)",
            ]),
            "ac_power",
        ),
        (
            "charge_increase_end",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:82%)",
            ]),
            "charge_increase",
        ),
        (
            "charge_increase_mid",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using Batt (Charge:83%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:78%)",
            ]),
            "charge_increase",
        ),
        (
            "ambiguous_power_line",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt Using AC (Charge:80%)",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:78%)",
            ]),
            "ambiguous",
        ),
        (
            "out_of_range_charge",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:105%)",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:80%)",
            ]),
            "ambiguous",
        ),
        (
            "orphan_wake",
            "2026-12-14 01:00:00 +0800 Wake \tWake from Deep Idle: Using BATT (Charge:80%)",
            "missing_sleep",
        ),
    )

    for name, payload, expected_cat in cases:
        rc, data, _, err = _parse_cli_json(payload)
        assert rc == 1 and err == "", (name, rc, err, data)
        assert data["status"] == "no_valid_samples", (name, data["status"])
        assert data["pass_verdict"] is None and data["hardware_verified"] is False
        assert data["counts"]["valid_sessions"] == 0, (name, data["counts"])
        assert data["sessions"] == [], (name, data["sessions"])
        assert data["summary"]["weighted_drain_pct_per_hour"] is None
        if expected_cat:
            assert data["rejected_categories"][expected_cat] >= 1, (name, data["rejected_categories"])

    # Clean session after a rejected duplicate-sleep segment is still recovered independently.
    mixed = "\n".join([
        "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:90%)",
        "2026-12-14 00:30:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:89%)",
        "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:88%)",
        "2026-12-14 02:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:88%)",
        "2026-12-14 04:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:86%)",
    ])
    res = sleep_evidence.analyze(mixed)
    assert res["counts"]["valid_sessions"] == 1
    assert res["counts"]["rejected_sessions"] == 1
    assert res["rejected_categories"]["duplicate_sleep"] == 1
    assert res["sessions"] == [
        {"duration_seconds": 7200, "dark_wake_count": 0, "battery_drain_pct": 2, "drain_pct_per_hour": 1.0}
    ]

    # CLI must reject extra positional file arguments rather than reading paths.
    rc, _, _ = _run_cli("", extra_args=["/etc/hosts"])
    assert rc == 2, rc


def test_time_boundaries() -> None:
    valid_cases: tuple[tuple[str, str, str, int], ...] = (
        ("midnight", "2026-12-14 23:30:00 +0800", "2026-12-15 01:30:00 +0800", 7200),
        ("year_rollover", "2026-12-31 23:00:00 +0800", "2027-01-01 01:00:00 +0800", 7200),
        ("leap_day", "2024-02-29 23:00:00 +0800", "2024-03-01 01:00:00 +0800", 7200),
        ("dst_shift", "2026-11-01 00:30:00 -0700", "2026-11-01 01:30:00 -0800", 7200),
        ("colon_tz_and_z", "2026-12-14 08:00:00 +08:00", "2026-12-14 02:00:00 Z", 7200),
    )
    for name, start_ts, end_ts, expect_sec in valid_cases:
        log = "\n".join([
            f"{start_ts} Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
            f"{end_ts} Wake  \tWake from Deep Idle: Using Batt (Charge:78%)",
        ])
        res = sleep_evidence.analyze(log)
        assert res["counts"]["valid_sessions"] == 1, (name, res)
        assert res["sessions"][0]["duration_seconds"] == expect_sec, (name, res["sessions"])
        assert res["sessions"][0]["drain_pct_per_hour"] == 1.0, (name, res["sessions"])

    anomaly_logs: tuple[tuple[str, str], ...] = (
        (
            "zero_duration",
            "\n".join([
                "2026-12-14 01:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:79%)",
            ]),
        ),
        (
            "backward_clock",
            "\n".join([
                "2026-12-14 02:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 01:59:59 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:79%)",
            ]),
        ),
        (
            "utc_backward_across_tz",
            "\n".join([
                "2026-12-14 01:00:00 +0000 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 02:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:79%)",
            ]),
        ),
        (
            "darkwake_out_of_order",
            "\n".join([
                "2026-12-14 01:00:00 +0800 Sleep    \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 00:50:00 +0800 DarkWake \tDarkWake from Deep Idle: Using Batt (Charge:79%)",
                "2026-12-14 02:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:78%)",
            ]),
        ),
        (
            "over_30_days",
            "\n".join([
                "2026-01-01 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-03-01 00:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:70%)",
            ]),
        ),
        (
            "missing_timezone_blocks_pairing",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 01:00:00 Wake        \tWake from Deep Idle: Using Batt (Charge:79%)",
                "2026-12-14 02:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:78%)",
            ]),
        ),
        (
            "invalid_calendar_date",
            "\n".join([
                "2026-02-29 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-03-01 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:79%)",
            ]),
        ),
        (
            "invalid_tz_offset",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep  \tEntering Sleep state: Using Batt (Charge:80%)",
                "2026-12-14 01:00:00 +08000 Wake  \tWake from Deep Idle: Using Batt (Charge:79%)",
                "2026-12-14 02:00:00 +0800 Wake   \tWake from Deep Idle: Using Batt (Charge:78%)",
            ]),
        ),
    )

    for name, payload in anomaly_logs:
        rc, data, _, err = _parse_cli_json(payload)
        assert rc == 1 and err == "", (name, rc, err)
        assert data["counts"]["valid_sessions"] == 0, (name, data["counts"])
        assert data["rejected_categories"]["time_anomaly"] >= 1, (name, data["rejected_categories"])


def test_redaction_and_readonly_boundaries() -> None:
    synthetic_mac = ":".join(("AA", "BB", "CC", "DD", "EE", "FF"))
    synthetic_home = "/".join(("", "Users", "canaryuser", "secret"))
    canaries = (
        "2026-12-14",
        "00:15:37",
        "02:15:37",
        "+0800",
        "12345678-90AB-CDEF-1234-567890ABCDEF",
        "FLMH-CANARY-HOST",
        "MacBookPro18,1",
        "CANARY_SERIAL_998877",
        synthetic_mac,
        synthetic_home,
        "CANARY_DRIVER_REASON",
        "com.canary.secretproc",
        "EC.LidOpen",
        "Clamshell Sleep",
        "CANARY_AC_REASON",
    )
    pos_log = "\n".join([
        "UUID: 12345678-90AB-CDEF-1234-567890ABCDEF",
        "2026-12-14 00:15:37 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep' FLMH-CANARY-HOST CANARY_SERIAL_998877 Using Batt (Charge:90%)",
        f"2026-12-14 01:15:37 +0800 DarkWake \tDarkWake from Deep Idle com.canary.secretproc {synthetic_mac} Using BATT (Charge:89%)",
        f"2026-12-14 02:15:37 +0800 Wake     \tWake from Deep Idle due to EC.LidOpen CANARY_DRIVER_REASON {synthetic_home} MacBookPro18,1 Using BATT (Charge:86%)",
    ])
    neg_log = "\n".join([
        "2026-12-14 00:15:37 +0800 Sleep \tEntering Sleep state CANARY_AC_REASON Using AC (Charge:90%)",
        "2026-12-14 02:15:37 +0800 Wake  \tWake from Deep Idle FLMH-CANARY-HOST Using AC (Charge:95%)",
    ])

    for payload, expected_rc in ((pos_log, 0), (neg_log, 1)):
        rc, data, out, err = _parse_cli_json(payload)
        assert rc == expected_rc and err == "", (rc, err)
        combined = out + err
        for canary in canaries:
            assert canary not in combined, f"Leaked canary {canary!r} in output"
        assert not DATE_RE.search(combined), f"Leaked date in output: {combined}"
        assert not TIME_RE.search(combined), f"Leaked time in output: {combined}"
        assert not UUID_RE.search(combined), f"Leaked UUID in output: {combined}"
        for sess in data["sessions"]:
            assert set(sess.keys()) == {
                "duration_seconds",
                "dark_wake_count",
                "battery_drain_pct",
                "drain_pct_per_hour",
            }

    # Static guard: script must never import subprocess/filesystem modules or call open().
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    forbidden_modules = {"subprocess", "os", "pathlib", "shutil", "tempfile", "socket", "urllib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_modules, alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_modules, node.module
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "open", "sleep_evidence.py must only read stdin"


def test_realistic_pmset_layouts_and_counterexamples() -> None:
    assert sleep_evidence._split_domain_message(
        "Sleep                 Entering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%) \t1800 secs \t0 secs"
    ) == (
        "Sleep",
        "Entering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%) \t1800 secs \t0 secs",
    )
    assert sleep_evidence._split_domain_message(
        "Wake                  Wake from Deep Idle [CDNVA] : due to EC.LidOpen Using BATT (Charge:86%) \t12 secs"
    ) == (
        "Wake",
        "Wake from Deep Idle [CDNVA] : due to EC.LidOpen Using BATT (Charge:86%) \t12 secs",
    )
    assert sleep_evidence._split_domain_message(
        "Wake Requests         [*process=powerd request=Maintenance]\t0 secs"
    ) == ("Wake Requests", "[*process=powerd request=Maintenance]\t0 secs")
    assert sleep_evidence._split_domain_message(
        "Wake Requests   \t [*process=powerd]\t0 secs"
    ) == ("Wake Requests", "[*process=powerd]\t0 secs")
    assert sleep_evidence._split_domain_message(
        "Wake Time             WakeTime: 1.250 sec\t"
    ) == ("Wake Time", "WakeTime: 1.250 sec")
    assert sleep_evidence._split_domain_message(
        "Wake Time\t  WakeTime: 1.250 sec\t1 secs"
    ) == ("Wake Time", "WakeTime: 1.250 sec\t1 secs")
    assert sleep_evidence._split_domain_message(
        "Sleep Services        Entering Sleep state\t0 secs"
    ) == ("Sleep Services", "Entering Sleep state\t0 secs")

    # Native space-separated domain/message with trailing tab durations + mixed space/tab rows.
    realistic_pos = "\n".join([
        "2026-12-14 00:00:00 +0800 Sleep                 Entering Sleep state due to 'Clamshell Sleep':TCPKeepAlive=active Using Batt (Charge:90%) \t1800 secs \t0 secs",
        "2026-12-14 00:20:00 +0800 Wake Requests         [*process=powerd request=Maintenance deltaSecs=3600]\t0 secs",
        "2026-12-14 00:30:00 +0800 DarkWake              DarkWake from Deep Idle [CDNP] : due to EC.RTC/Maintenance Using BATT (Charge:89%)\t30 secs",
        "2026-12-14 01:00:00 +0800 Wake                  Full Wake promotion (reason 1) 150 ms Using Batt (Charge:88%)\t0 secs",
        "2026-12-14 01:30:00 +0800 Wake                  Wake completed Using BATT (Charge:87%)\t0 secs",
        "2026-12-14 02:00:00 +0800 Wake                  Wake from Deep Idle [CDNVA] : due to EC.LidOpen/Lid Open Using BATT (Charge:86%) \t12 secs",
        "2026-12-14 02:00:01 +0800 Wake Time             WakeTime: 1.250 sec\t0 secs",
        "2026-12-14 03:00:00 +0800 Sleep\t   Entering Sleep state due to 'Idle Sleep': Using Batt (Charge:86%) \t3600 secs",
        "2026-12-14 04:00:00 +0800 Wake   \tDarkWake to Full Wake from Deep Idle [CDNVA] : due to HID Activity Using Batt (Charge:85%)\t5 secs",
    ]) + "\n"
    rc, data, _, err = _parse_cli_json(realistic_pos)
    assert rc == 0 and err == "", (rc, err, data)
    assert data["counts"]["valid_sessions"] == 2
    assert data["counts"]["rejected_sessions"] == 0
    assert data["counts"]["dark_wake_events"] == 1
    assert data["counts"]["wake_events"] == 2
    assert data["sessions"] == [
        {"duration_seconds": 7200, "dark_wake_count": 1, "battery_drain_pct": 4, "drain_pct_per_hour": 2.0},
        {"duration_seconds": 3600, "dark_wake_count": 0, "battery_drain_pct": 1, "drain_pct_per_hour": 1.0},
    ]

    # Non-full Wake notices, Wake Requests, Wake Time, and DarkWake under Wake must never close Sleep.
    non_full_wake_log = "\n".join([
        "2026-12-14 00:00:00 +0800 Sleep                 Entering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%) \t1800 secs",
        "2026-12-14 00:20:00 +0800 Wake                  Wake completed Using BATT (Charge:89%)\t0 secs",
        "2026-12-14 00:30:00 +0800 Wake                  Full Wake promotion (reason 1) 150 ms Using Batt (Charge:88%)\t",
        "2026-12-14 00:35:00 +0800 Wake                  HID Activity Using Batt (Charge:88%)\t",
        "2026-12-14 00:40:00 +0800 Wake Requests         Wake from Deep Idle: Using Batt (Charge:88%)\t0 secs",
        "2026-12-14 00:45:00 +0800 Wake Time             WakeTime: 1.250 sec Using Batt (Charge:88%)\t0 secs",
        "2026-12-14 00:50:00 +0800 Wake                  DarkWake from Deep Idle [CDNP] : due to EC.RTC/Maintenance Using BATT (Charge:88%)\t30 secs",
    ]) + "\n"
    rc, data, _, err = _parse_cli_json(non_full_wake_log)
    assert rc == 1 and err == "", (rc, err, data)
    assert data["counts"]["valid_sessions"] == 0
    assert data["counts"]["sleep_events"] == 1
    assert data["counts"]["dark_wake_events"] == 1
    assert data["counts"]["wake_events"] == 0
    assert data["rejected_categories"]["missing_wake"] == 1

    # Overly long charge numbers must be rejected without triggering int-conversion ValueError.
    for huge_digits in ("9" * 5000, "-" + "9" * 5000, "0" * 5000 + "80"):
        assert sleep_evidence._parse_power(f"Using Batt (Charge:{huge_digits}%)") == ("batt", None, True)
        huge_log = "\n".join([
            f"2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state: Using Batt (Charge:{huge_digits}%)",
            "2026-12-14 01:00:00 +0800 Wake  \tWake from Deep Idle: Using Batt (Charge:80%)",
        ]) + "\n"
        rc, data, _, err = _parse_cli_json(huge_log)
        assert rc == 1 and err == "", (rc, err, data)
        assert data["counts"]["valid_sessions"] == 0
        assert data["rejected_categories"]["ambiguous"] >= 1


def test_fullwake_and_maintenance_sleep_cycles() -> None:
    assert sleep_evidence._classify_event(
        "Wake", "DarkWake to FullWake from Deep Idle [CDNVA] : due to EC.LidOpen Using BATT (Charge:85%)"
    ) == "wake"
    assert sleep_evidence._classify_event(
        "Wake", "FullWake promotion (reason 1) 150 ms Using Batt (Charge:88%)"
    ) == "other"

    overnight = "\n".join([
        "2026-12-14 00:00:00 +0800 Sleep                 Entering Sleep state due to 'Clamshell Sleep':TCPKeepAlive=active Using Batt (Charge:90%) \t7200 secs",
        "2026-12-14 02:00:00 +0800 DarkWake              DarkWake from Deep Idle [CDNP] : due to EC.RTC/Maintenance Using BATT (Charge:89%)\t30 secs",
        "2026-12-14 02:00:30 +0800 Sleep                 Entering Sleep state due to 'Maintenance Sleep':TCPKeepAlive=active Using Batt (Charge:89%)\t10770 secs",
        "2026-12-14 05:00:00 +0800 DarkWake              DarkWake from Deep Idle [CDNP] : due to EC.RTC/Maintenance Using BATT (Charge:87%)\t45 secs",
        "2026-12-14 05:00:45 +0800 Sleep                 Entering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:87%)\t10755 secs",
        "2026-12-14 08:00:00 +0800 Wake                  DarkWake to FullWake from Deep Idle [CDNVA] : due to EC.LidOpen/Lid Open Using BATT (Charge:85%)\t10 secs",
    ]) + "\n"
    rc, data, _, err = _parse_cli_json(overnight)
    assert rc == 0 and err == "", (rc, err, data)
    assert data["counts"]["valid_sessions"] == 1
    assert data["counts"]["rejected_sessions"] == 0
    assert data["counts"]["sleep_events"] == 3
    assert data["counts"]["dark_wake_events"] == 2
    assert data["counts"]["wake_events"] == 1
    assert all(v == 0 for v in data["rejected_categories"].values()), data["rejected_categories"]
    assert data["sessions"] == [
        {"duration_seconds": 28800, "dark_wake_count": 2, "battery_drain_pct": 5, "drain_pct_per_hour": 0.625}
    ]
    assert data["summary"] == {
        "total_duration_seconds": 28800,
        "total_dark_wake_count": 2,
        "total_battery_drain_pct": 5,
        "weighted_drain_pct_per_hour": 0.625,
    }

    neg_cases: tuple[tuple[str, str, str], ...] = (
        (
            "maintenance_sleep_without_darkwake",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 Sleep \tEntering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:89%)",
                "2026-12-14 01:00:00 +0800 Wake  \tDarkWake to FullWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "duplicate_sleep",
        ),
        (
            "repeated_maintenance_sleep_without_second_darkwake",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:31:00 +0800 Sleep    \tEntering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:89%)",
                "2026-12-14 00:45:00 +0800 Sleep    \tEntering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:88%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "duplicate_sleep",
        ),
        (
            "non_maintenance_sleep_after_darkwake",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:31:00 +0800 Sleep    \tEntering Sleep state due to 'Idle Sleep': Using Batt (Charge:89%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "duplicate_sleep",
        ),
        (
            "maintenance_sleep_ac_power",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:31:00 +0800 Sleep    \tEntering Sleep state due to 'Maintenance Sleep': Using AC (Charge:89%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "ac_power",
        ),
        (
            "maintenance_sleep_charge_increase",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:31:00 +0800 Sleep    \tEntering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:90%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "charge_increase",
        ),
        (
            "maintenance_sleep_last_charge_rebound",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:31:00 +0800 Sleep    \tEntering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:87%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "charge_increase",
        ),
        (
            "maintenance_sleep_time_regression",
            "\n".join([
                "2026-12-14 00:00:00 +0800 Sleep    \tEntering Sleep state due to 'Clamshell Sleep': Using Batt (Charge:90%)",
                "2026-12-14 00:30:00 +0800 DarkWake \tDarkWake from Deep Idle: Using BATT (Charge:89%)",
                "2026-12-14 00:29:00 +0800 Sleep    \tEntering Sleep state due to 'Maintenance Sleep': Using Batt (Charge:89%)",
                "2026-12-14 01:00:00 +0800 Wake     \tWake from Deep Idle: Using Batt (Charge:88%)",
            ]),
            "time_anomaly",
        ),
    )
    for name, payload, expected_cat in neg_cases:
        res = sleep_evidence.analyze(payload)
        assert res["counts"]["valid_sessions"] == 0, (name, res["counts"])
        assert res["counts"]["rejected_sessions"] == 1, (name, res["counts"])
        assert res["sessions"] == [], (name, res["sessions"])
        assert res["rejected_categories"][expected_cat] == 1, (name, res["rejected_categories"])
        if expected_cat != "duplicate_sleep":
            assert res["rejected_categories"]["duplicate_sleep"] == 0, (name, res["rejected_categories"])


def main() -> int:
    for fn in (
        test_cli_positive_samples,
        test_cli_negative_cases,
        test_time_boundaries,
        test_redaction_and_readonly_boundaries,
        test_realistic_pmset_layouts_and_counterexamples,
        test_fullwake_and_maintenance_sleep_cycles,
    ):
        fn()
    print("PASS: sleep_evidence CLI, negative pairing, redaction, and time boundary checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
