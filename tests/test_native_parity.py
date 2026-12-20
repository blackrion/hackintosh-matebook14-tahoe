#!/usr/bin/env python3
"""Offline unit tests for native_parity.py parsers, privacy hygiene and report rendering."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

from _paths import REPO, run_cases

sys.path.insert(0, str(REPO / "platform/tools"))
import native_parity as np  # noqa: E402


SAMPLE_PMSET_G = """\
System-wide power settings:
 SleepDisabled\t\t1
Currently in use:
 standby              1
 hibernatemode        0
 powernap             0
 tcpkeepalive         0
"""

SAMPLE_ASSERTIONS = """\
Assertion status system-wide:
   BackgroundTask                 0
   PreventUserIdleSystemSleep     1
   PreventSystemSleep             0
Listed by owning process:
   pid 412(coreaudiod): [0x00001234] 00:05:10 PreventUserIdleSystemSleep named: "com.apple.audio.context"
   pid 108(WindowServer): [0x00005678] 00:10:00 PreventUserIdleDisplaySleep named: "display"
"""

SAMPLE_PMSET_LOG = """\
2026-12-18 23:00:00 +0800 Sleep               \tEntering Sleep state due to 'Clamshell Sleep':TCPKeepAlive=inactive Using Batt (Charge:80%)
2026-12-19 01:15:00 +0800 DarkWake            \tDarkWake from Deep Idle [CDNP] : due to XHC1/HID Activity Using BATT (Charge:79%)
2026-12-19 07:00:00 +0800 Wake                \tWake from Deep Idle [CDNVA] : due to LID/Lid Open Using BATT (Charge:74%) WakeTime: 1.252 sec
"""

SYNTHETIC_BSSID = ":".join(["aa", "bb", "cc", "dd", "ee", "ff"])

SAMPLE_AIRPORT = f"""\
      Current Network Information:
        MySecretHomeWiFi:
          PHY Mode: 802.11ax
          BSSID: {SYNTHETIC_BSSID}
          Channel: 44 (5GHz, 160MHz)
          Status: Connected
          Transmit Rate: 1729
"""


def test_parse_pmset_settings():
    parsed = np.parse_pmset_settings(SAMPLE_PMSET_G)
    assert parsed["SleepDisabled"] == 1
    assert parsed["hibernatemode"] == 0
    assert parsed["powernap"] == 0
    assert parsed["standby"] == 1


def test_parse_pmset_assertions():
    parsed = np.parse_pmset_assertions(SAMPLE_ASSERTIONS)
    assert parsed["counts"]["PreventUserIdleSystemSleep"] == 1
    assert len(parsed["sleep_blockers"]) == 1
    assert parsed["sleep_blockers"][0]["process"] == "coreaudiod"
    assert "reason" not in parsed["sleep_blockers"][0]


def test_parse_pmset_log_and_drain():
    parsed = np.parse_pmset_log(SAMPLE_PMSET_LOG)
    assert parsed["sleep_entries"] == 1
    assert parsed["dark_wakes"] == 1
    assert parsed["dark_wake_reasons"] == {"XHC1": 1}
    assert parsed["full_wakes"] == 1
    assert parsed["max_wake_time_s"] == 1.252
    assert len(parsed["battery_sleep_sessions"]) == 1
    session = parsed["battery_sleep_sessions"][0]
    assert session["hours"] == 8.0 and session["drop_pct"] == 6 and session["pct_per_hour"] == 0.75
    assert parsed["max_drain_pct_per_h"] == 0.75
    for line in ("HID Activity", "Lid Open"):
        changed = SAMPLE_PMSET_LOG.replace(line + " Using BATT", line + " Using AC")
        assert not np.parse_pmset_log(changed)["battery_sleep_sessions"]


def test_no_sleep_signoff_or_battery_id():
    with patch.object(np, "_run") as run:
        run.return_value.stdout = SAMPLE_PMSET_G + SAMPLE_PMSET_LOG + "\nInternalBattery-0 (id=98765432) 64%;"
        result = np.check_power_sleep_audit()
        assert result["status"] == "WARN"
        assert result["data"]["battery"] == "64%" and "98765432" not in repr(result)


def test_parse_wifi_link_sanitizes_ssid_and_bssid():
    parsed = np.parse_wifi_link(SAMPLE_AIRPORT)
    assert parsed == {
        "status": "Connected",
        "phy_mode": "802.11ax",
        "band": "5GHz",
        "channel_width_mhz": 160,
        "tx_rate_mbps": 1729,
    }
    blob = repr(parsed)
    assert "MySecretHomeWiFi" not in blob
    assert SYNTHETIC_BSSID not in blob
    cw = np.parse_wifi_link("corewlan power=true phy=6 tx=2401 width=4 band=2\n")
    assert cw == {
        "status": "Connected",
        "phy_mode": "802.11ax",
        "band": "5GHz",
        "channel_width_mhz": 160,
        "tx_rate_mbps": 2401,
    }


def test_parse_nvmtl_stage():
    repo_allow = (REPO / "subsystems/security/nvmtl-allow.txt").read_text()
    info = np.parse_nvmtl_stage(repo_allow)
    assert info["stage"] == "phase3"
    assert info["denies"] == 0
    assert info["allows"] >= 7


def test_render_report():
    rows = [
        {"id": "identity_trust", "status": "PASS", "summary": "ok"},
        {"id": "videotoolbox_hw", "status": "SKIP", "summary": "opt-in"},
        {"id": "power_sleep_audit", "status": "WARN", "summary": "wake slow"},
    ]
    out = np.render_report(rows, show_external=True)
    assert "Totals: PASS=1 WARN=1 SKIP=1 FAIL=0" in out
    assert "WebGPU CTS" in out and "Khronos WebGL 2.0 CTS" in out
    compact = np.render_report(rows, show_external=False)
    assert "WebGPU CTS" not in compact


def test_vt_first_use_and_transfer():
    with patch.object(np, "_run") as run, patch.object(np, "_ensure_probe", return_value=Path("probe")):
        assert np.check_vt_transfer(False)["status"] == "SKIP"
        run.assert_not_called()
        cp = run.return_value
        cp.returncode = 0
        cp.stdout = "cold 0/5 hardware sessions\nmetal 5/5 hardware sessions\n"
        assert np.check_videotoolbox_hw(True)["status"] == "WARN"
        cp.stdout = cp.stdout.replace("0/5", "5/5")
        assert np.check_videotoolbox_hw(True)["status"] == "PASS"
        cp.stdout = "cold 5/5 hardware sessions\nmetal 4/5 hardware sessions\n"
        assert np.check_videotoolbox_hw(True)["status"] == "FAIL"
        cp.stdout = "".join(f"{fmt} BGRA PASS 1.23 ms\n" for fmt in ("x420", "420v", "xf20", "420f"))
        assert np.check_vt_transfer(True)["status"] == "PASS"
        cp.returncode = 1
        assert np.check_vt_transfer(True)["status"] == "FAIL"
        cp.returncode = 0
        cp.stdout = cp.stdout.replace("xf20", "x420")
        assert np.check_vt_transfer(True)["status"] == "FAIL"


def test_probe_arch_selection():
    with patch.dict("os.environ", {}, clear=True):
        with patch.object(np.platform, "machine", return_value="arm64"):
            assert np._probe_arch() == "arm64"
        with patch.object(np.platform, "machine", return_value="x86_64"):
            assert np._probe_arch() == "x86_64"
        assert np._probe_arch("arm64") == "arm64"
        assert np._probe_arch("x86_64") == "x86_64"
    with patch.dict("os.environ", {"FLMH_PROBE_ARCH": "arm64"}, clear=True):
        assert np._probe_arch() == "arm64"


if __name__ == "__main__":
    run_cases(globals())
