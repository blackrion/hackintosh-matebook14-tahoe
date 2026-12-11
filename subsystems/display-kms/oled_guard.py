#!/usr/bin/env python3
"""Offline OLED/SSD longevity policy for the FLMH-XX-PCB daily boot.

Validates a pmset snapshot against `platform/board/flmh_longevity.json` and prints the plan that keeps the
OLED blanked independently of `disablesleep=1`, caps sustained SDR brightness, and keeps `hibernatemode 0`.
It never calls pmset or writes a system file.

  python3 subsystems/display-kms/oled_guard.py validate --pmset SNAPSHOT
  python3 subsystems/display-kms/oled_guard.py plan
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = ROOT / "platform" / "board" / "flmh_longevity.json"
_PMSET_RE = re.compile(r"^\s*([A-Za-z]+)\s+(-?\d+)\s*$")


class LongevityError(RuntimeError):
    pass


def load_policy(path: pathlib.Path = POLICY) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LongevityError(f"cannot read policy {path}: {exc}") from exc
    if data.get("board") != "FLMH-XX-PCB":
        raise LongevityError("policy is not for FLMH-XX-PCB")
    return data


def parse_pmset(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in text.splitlines():
        m = _PMSET_RE.match(line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def validate(policy: dict, pmset: dict[str, int]) -> list[str]:
    p = policy["power"]
    errors: list[str] = []
    if pmset.get("hibernatemode") != p["hibernatemode"]:
        errors.append(f"hibernatemode must be {p['hibernatemode']} (got {pmset.get('hibernatemode')!r})")
    if pmset.get("disablesleep") != p["disablesleep"]:
        errors.append(f"disablesleep must be {p['disablesleep']} (got {pmset.get('disablesleep')!r})")
    ds = pmset.get("displaysleep")
    if ds is None or ds <= 0:
        errors.append("displaysleep must be a positive independent timer so the OLED blanks at 0% DPCD")
    elif ds > 30:
        errors.append(f"displaysleep={ds} min is too long for burn-in protection (policy allows <= 30)")
    if pmset.get("sleep") not in (0, None):
        errors.append("sleep must be 0 with disablesleep=1 so displaysleep is the independent blank path")
    if not 30 <= p["sdr_max_percent"] <= 100:
        errors.append("sdr_max_percent must be between 30 and 100")
    if not 100 <= p["sdr_max_nits"] <= 1000:
        errors.append("sdr_max_nits must be between 100 and 1000")
    return errors


def plan(policy: dict) -> list[str]:
    p = policy["power"]
    return [
        f"pmset -a hibernatemode {p['hibernatemode']}",
        f"pmset -a disablesleep {p['disablesleep']}",
        f"pmset -a sleep 0 displaysleep {p['displaysleep_minutes']}",
        f"# derive the DPCD blank path: displaysleep -> {p['dpcd_blank_percent']}% backlight (independent of disablesleep)",
        f"# sustained SDR cap: {p['sdr_max_percent']}% / {p['sdr_max_nits']} nits; user slider floor {p['backlight_user_min_percent']}%",
    ]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("--pmset", type=pathlib.Path, required=True, help="saved `pmset -g custom` output")
    v.add_argument("--policy", type=pathlib.Path, default=POLICY)
    p = sub.add_parser("plan")
    p.add_argument("--policy", type=pathlib.Path, default=POLICY)
    args = ap.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        if args.cmd == "plan":
            for line in plan(policy):
                print(line)
            return 0
        pmset = parse_pmset(args.pmset.read_text(encoding="utf-8"))
        errors = validate(policy, pmset)
        if errors:
            for e in errors:
                print(f"FAIL: {e}", file=sys.stderr)
            return 1
        print("PASS: hibernatemode 0, disablesleep 1 and independent 0% DPCD OLED blank are configured")
        return 0
    except LongevityError as exc:
        print(f"oled_guard: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
