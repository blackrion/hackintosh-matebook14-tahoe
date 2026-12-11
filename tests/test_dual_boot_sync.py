#!/usr/bin/env python3
"""Read-only Windows/macOS UTC clock and Bluetooth key reconciliation plan."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "platform-ec"))

import dual_boot_sync  # noqa: E402


def _snapshot() -> dict:
    return {
        "macos": {"timezone": "Asia/Shanghai", "utc_offset_seconds": 28800, "unix_time": 1765432100,
                  "bluetooth": {"devices": {"bt-dev-01": "mac-key", "bt-dev-02": "only-mac"}}},
        "windows": {"timezone": "China Standard Time", "utc_offset_seconds": 28800, "unix_time": 1765432105,
                    "real_time_is_universal": 0,
                    "bluetooth": {"devices": {"bt-dev-01": "win-key", "bt-dev-03": "only-win"}}},
    }


def test_plan_clock_and_keys() -> str:
    lines = dual_boot_sync.plan(_snapshot())
    text = "\n".join(lines)
    assert "RealTimeIsUniversal /t REG_DWORD /d 1" in text
    assert "clock skew 5s" in text
    assert "key mismatch: BT-DEV-01" in text
    assert "missing on Windows: BT-DEV-02" in text
    assert "missing on macOS: BT-DEV-03" in text
    assert all("write" not in l.lower() or l.startswith("#") for l in lines if l)
    return "PASS: dual-boot plan fixes RealTimeIsUniversal, reports skew and diffs Bluetooth keys read-only"


def test_aligned_keys_and_disk_path_refusal() -> str:
    snap = _snapshot()
    snap["windows"]["real_time_is_universal"] = 1
    snap["windows"]["unix_time"] = snap["macos"]["unix_time"]
    snap["windows"]["bluetooth"]["devices"] = {"bt-dev-01": "mac-key", "bt-dev-02": "only-mac"}
    text = "\n".join(dual_boot_sync.plan(snap))
    assert "already aligned" in text and "clock skew 0s" in text
    snap["windows"]["bogus"] = "disk0s1"
    try:
        dual_boot_sync.plan(snap)
    except dual_boot_sync.SyncError as exc:
        assert "disk0s1" in str(exc)
    else:
        raise AssertionError("a snapshot mentioning disk0s1 must be refused")
    return "PASS: aligned snapshot is clean and any disk0s1 reference is refused"


def test_cli_refuses_apply() -> str:
    with tempfile.TemporaryDirectory() as td:
        path = pathlib.Path(td) / "snap.json"
        path.write_text(json.dumps(_snapshot()))
        assert dual_boot_sync.main(["--snapshot", str(path), "--apply"]) == 2
        assert dual_boot_sync.main(["--snapshot", str(path), "--dry-run", "--json"]) == 0
    return "PASS: dual-boot sync refuses --apply and emits a JSON dry-run plan"


def main() -> int:
    print(test_plan_clock_and_keys())
    print(test_aligned_keys_and_disk_path_refusal())
    print(test_cli_refuses_apply())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
