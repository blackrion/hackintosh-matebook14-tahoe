#!/usr/bin/env python3
"""Read-only Windows 11 + macOS UTC clock and Bluetooth pairing-key reconciliation plan.

The inputs are exported snapshots, never live disks: `--snapshot` is a JSON blob with macOS and Windows time zone,
`RealTimeIsUniversal`, Unix time and Bluetooth key stores.  The tool prints the registry/Bluetooth actions a human
would take; it never mounts, writes, or even probes the Windows ESP or `/Volumes/EFI`.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

FORBIDDEN_PATHS = ("disk" + "0s1", "/Volumes/OC_ESP", "/Volumes/EFI")


class SyncError(RuntimeError):
    pass


def load_snapshot(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SyncError(f"cannot read snapshot {path}: {exc}") from exc
    for side in ("macos", "windows"):
        if not isinstance(data.get(side), dict):
            raise SyncError(f"snapshot lacks {side!r} object")
    return data


def _check_no_disk_paths(data: object) -> None:
    text = json.dumps(data)
    for bad in FORBIDDEN_PATHS:
        if bad in text:
            raise SyncError(f"snapshot references {bad}; refusing a disk-touching plan")


def _bt_keys(side: dict) -> dict[str, str]:
    bt = side.get("bluetooth") or {}
    devices = bt.get("devices") or {}
    if not isinstance(devices, dict):
        raise SyncError("bluetooth.devices must be an object")
    return {str(k).upper(): str(v) for k, v in devices.items()}


def plan(snapshot: dict) -> list[str]:
    _check_no_disk_paths(snapshot)
    mac, win = snapshot["macos"], snapshot["windows"]
    lines = ["# dry-run: read-only plan; no registry, disk or Bluetooth store is written"]
    mac_tz, win_tz = mac.get("timezone"), win.get("timezone")
    mac_off, win_off = mac.get("utc_offset_seconds"), win.get("utc_offset_seconds")
    if mac_off is None or win_off is None:
        raise SyncError("both sides need utc_offset_seconds")
    if mac_off != win_off:
        lines.append(f"# WARNING: timezone offset mismatch macOS={mac_off}s windows={win_off}s ({mac_tz} vs {win_tz})")
    else:
        lines.append(f"# UTC offset aligned: {mac_off}s ({mac_tz} / {win_tz})")
    if win.get("real_time_is_universal") != 1:
        lines.append(r"reg add HKLM\SYSTEM\CurrentControlSet\Control\TimeZoneInformation /v RealTimeIsUniversal /t REG_DWORD /d 1 /f")
    else:
        lines.append("# RealTimeIsUniversal already 1")
    skew = abs(int(mac.get("unix_time", 0)) - int(win.get("unix_time", 0)))
    if skew > 2:
        lines.append(f"# clock skew {skew}s: sync both sides with SNTP before writing keys")
        lines.append("sntp -sS time.apple.com  # macOS side, manual")
    else:
        lines.append(f"# clock skew {skew}s (within 2s)")
    mac_keys, win_keys = _bt_keys(mac), _bt_keys(win)
    missing = sorted(set(mac_keys) - set(win_keys))
    extra = sorted(set(win_keys) - set(mac_keys))
    mismatch = sorted(a for a in set(mac_keys) & set(win_keys) if mac_keys[a] != win_keys[a])
    lines.append(f"# Bluetooth keys: macOS={len(mac_keys)} windows={len(win_keys)}")
    for a in missing:
        lines.append(f"# missing on Windows: {a} (export from macOS, import manually)")
    for a in extra:
        lines.append(f"# missing on macOS: {a} (export from Windows, import manually)")
    for a in mismatch:
        lines.append(f"# key mismatch: {a} (choose the side that still pairs, then import the other way)")
    if not (missing or extra or mismatch):
        lines.append("# Bluetooth pairing keys already aligned")
    return lines


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", type=pathlib.Path, required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry-run", action="store_true", default=True, help="accepted for symmetry; there is no write mode")
    ap.add_argument("--apply", action="store_true", help="refused: this tool is deliberately read-only")
    args = ap.parse_args(argv)
    try:
        if args.apply:
            raise SyncError("--apply is refused: export snapshots and apply changes manually")
        snapshot = load_snapshot(args.snapshot)
        lines = plan(snapshot)
        if args.json:
            print(json.dumps({"plan": lines}, indent=2, sort_keys=True))
        else:
            print("\n".join(lines))
        return 0
    except SyncError as exc:
        print(f"dual_boot_sync: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
