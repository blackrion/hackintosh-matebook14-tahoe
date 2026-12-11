#!/usr/bin/env python3
"""Offline Huawei WMI/EC battery-threshold and VirtualSMC telemetry planner.

The DSDT exposes `_SB.PC00.LPCB.HWEC.BAT0` plus the 5-argument `ECCD` method, and `_SB.WMI1` for the vendor WMI
surface.  This tool only reads a DSDT dump and prints a plan: it never writes EC registers, WMI buffers or plists.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = ROOT / "platform" / "board" / "flmh_platform_ec.json"
MARKERS = ("BAT0", "ECCD", "WMI1", "TMP1", "FAN1", "FAN2")
UNITS = {"celsius_x256", "rpm", "millivolt", "milliamp"}


class PlatformEcError(RuntimeError):
    pass


def load_policy(path: pathlib.Path = POLICY) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlatformEcError(f"cannot read policy {path}: {exc}") from exc
    if data.get("board") != "FLMH-XX-PCB":
        raise PlatformEcError("policy is not for FLMH-XX-PCB")
    return data


def inspect_dsdt(path: pathlib.Path, markers: tuple[str, ...] = MARKERS) -> dict:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PlatformEcError(f"cannot read DSDT {path}: {exc}") from exc
    found = {m: (m.encode("ascii") in raw) for m in markers}
    missing = [m for m, ok in found.items() if not ok]
    if missing:
        raise PlatformEcError("DSDT lacks required Huawei/EC markers: " + ", ".join(missing))
    return found


def validate(policy: dict, dsdt_markers: dict) -> list[str]:
    errors = []
    limit = policy["battery"]["charge_limit_percent"]
    if not 50 <= limit <= 100:
        errors.append("battery.charge_limit_percent must be between 50 and 100")
    for sensor in policy["smc_sensors"]:
        key = sensor.get("smc_key", "")
        if len(key) != 4:
            errors.append(f"VirtualSMC key {key!r} must be 4 characters")
        if sensor.get("unit") not in UNITS:
            errors.append(f"{key}: unsupported unit {sensor.get('unit')!r}")
        if not dsdt_markers.get(sensor.get("source", "")):
            errors.append(f"{key}: source {sensor.get('source')!r} is not present in the DSDT")
    if len({s["smc_key"] for s in policy["smc_sensors"]}) != len(policy["smc_sensors"]):
        errors.append("duplicate VirtualSMC key")
    return errors


def plan(policy: dict) -> list[str]:
    b = policy["battery"]
    ec_args = list(b["ec_args"])
    idx = int(b.get("limit_arg_index", len(ec_args) - 1))
    if not 0 <= idx < len(ec_args):
        raise PlatformEcError(f"limit_arg_index {idx} is outside ec_args")
    ec_args[idx] = b["charge_limit_percent"]
    args = ", ".join(str(a) for a in ec_args)
    lines = [
        f"# dry-run: no EC/WMI write is performed by this tool",
        f"battery threshold: {b['charge_limit_percent']}% on {b['acpi_path']}",
        f"{b['ec_method']}({args})  # vendor charge-control command from DSDT _INI",
        f"WMI: {policy['wmi']['device']} (_WDG GUIDs read-only; no buffer write)",
        "VirtualSMC telemetry:",
    ]
    lines += [f"  {s['smc_key']} <- {s['source']} ({s['unit']}): {s['description']}" for s in policy["smc_sensors"]]
    return lines


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsdt", type=pathlib.Path, default=ROOT / "subsystems/acpi/artifacts/dump/DSDT.aml")
    ap.add_argument("--policy", type=pathlib.Path, default=POLICY)
    ap.add_argument("--limit", type=int, help="override the planned charge limit (still plan-only)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        markers = inspect_dsdt(args.dsdt)
        if args.limit is not None:
            policy["battery"]["charge_limit_percent"] = args.limit
        errors = validate(policy, markers)
        if errors:
            for e in errors:
                print(f"FAIL: {e}", file=sys.stderr)
            return 1
        lines = plan(policy)
        if args.json:
            print(json.dumps({"markers": markers, "plan": lines}, indent=2, sort_keys=True))
        else:
            print("\n".join(lines))
        return 0
    except PlatformEcError as exc:
        print(f"huawei_wmi: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
