#!/usr/bin/env python3
"""Read-only macOS `pmset -g log` stdin parser for #27 sleep-drain evidence.

Reads `pmset -g log` text strictly from stdin and emits redacted JSON containing
only counts, rejection categories, sleep durations, dark-wake counts, battery
drain percentage points, and drain rate per hour. Never invokes `pmset`, reads
or writes files, mutates system state, or grants an automatic pass verdict.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import json
import re
import sys
from typing import TextIO

MAX_DURATION_SECONDS = 30 * 24 * 3600

CATEGORY_KEYS: tuple[str, ...] = (
    "missing_sleep",
    "missing_wake",
    "missing_battery_data",
    "ac_power",
    "charge_increase",
    "time_anomaly",
    "duplicate_sleep",
    "cross_reboot",
    "ambiguous",
)

LIMITATIONS: dict[str, object] = {
    "does_not_prove": [
        "pc10_residency",
        "slp_s0_residency",
        "post_wake_usability",
        "overnight_stability",
    ],
    "auto_pass_allowed": False,
    "note": (
        "pmset -g log only records OS power-management transitions and battery "
        "percentage; it cannot prove PC10, SLP_S0, post-wake usability, or "
        "overnight stability, and never produces an automatic pass."
    ),
}

_MULTIWORD_DOMAINS: tuple[str, ...] = (
    "Wake Requests",
    "Wake Details",
    "Wake Time",
    "Sleep Services",
    "Kernel Client Acks",
    "PM Client Acks",
    "PM Connection",
)
_REBOOT_DOMAINS = frozenset({"Start", "Shutdown", "Reboot", "Failure"})
_NON_REBOOT_DOMAINS = frozenset({
    "Assertions",
    "Wake Requests",
    "Wake Details",
    "Wake Time",
    "Kernel Client Acks",
    "PM Client Acks",
})

_LINE_RE = re.compile(
    r"^\s*([0-9]{4}-[0-9]{2}-[0-9]{2})[ T]([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]+))?\s+(.*)$"
)
_TZ_PREFIX_RE = re.compile(r"^(Z|[+-][0-9]{2}:?[0-9]{2})(?:\s+(.*))?$")
_BAD_TZ_PREFIX_RE = re.compile(r"^[+-]\S+\s+(.*)$")
_USING_BATT_RE = re.compile(r"\bUsing\s+Batt\b", re.IGNORECASE)
_USING_AC_RE = re.compile(r"\bUsing\s+AC\b", re.IGNORECASE)
_CHARGE_RE = re.compile(r"\(\s*Charge\s*:\s*(-?[0-9]+)\s*%\s*\)", re.IGNORECASE)
_FULL_WAKE_MSG_RE = re.compile(
    r"^(?:(?:Full\s*)?Wake\s+from\b|DarkWake\s+to\s+Full\s*Wake\b)",
    re.IGNORECASE,
)
_DARKWAKE_MSG_RE = re.compile(r"^DarkWake\b", re.IGNORECASE)
_MAINTENANCE_SLEEP_MSG_RE = re.compile(
    r"^Entering\s+Sleep\s+state\s+due\s+to\s+'Maintenance\s+Sleep'(?:[:\s]|$)",
    re.IGNORECASE,
)
_REBOOT_MSG_RE = re.compile(
    r"\b(?:powerd process is started|Entering Shutdown state|Sleep/Wake failure)\b",
    re.IGNORECASE,
)


@dataclass
class _PendingSession:
    start_ts: datetime
    last_ts: datetime
    start_charge: int | None
    last_charge: int | None
    dark_wake_count: int = 0
    in_dark_wake: bool = False
    reasons: set[str] = field(default_factory=set)


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 3)


def _parse_iso(date_s: str, time_s: str, frac: str | None, tz_raw: str) -> datetime | None:
    if frac and len(frac) > 6:
        return None
    tz = "+00:00" if tz_raw == "Z" else (tz_raw if ":" in tz_raw else f"{tz_raw[:3]}:{tz_raw[3:]}")
    frac_s = f".{frac.ljust(6, '0')}" if frac else ""
    try:
        return datetime.fromisoformat(f"{date_s}T{time_s}{frac_s}{tz}")
    except ValueError:
        return None


def _split_domain_message(rest: str) -> tuple[str, str]:
    text = rest.lstrip()
    if not text:
        return "", ""
    for domain in _MULTIWORD_DOMAINS:
        if text == domain or (text.startswith(domain) and text[len(domain)].isspace()):
            return domain, text[len(domain):].strip()
    parts = text.split(None, 1)
    return parts[0], (parts[1].strip() if len(parts) > 1 else "")


def _classify_event(domain: str, message: str) -> str:
    if domain in _REBOOT_DOMAINS:
        return "reboot"
    if domain not in _NON_REBOOT_DOMAINS and _REBOOT_MSG_RE.search(message):
        return "reboot"
    if domain == "Sleep":
        return "sleep"
    if domain == "DarkWake":
        return "dark_wake"
    if domain == "Wake":
        if _FULL_WAKE_MSG_RE.match(message):
            return "wake"
        if _DARKWAKE_MSG_RE.match(message):
            return "dark_wake"
    return "other"


def _parse_line(raw_line: str) -> tuple[datetime | None, str, str, bool] | None:
    m = _LINE_RE.match(raw_line)
    if not m:
        return None
    date_s, time_s, frac, rest = m.groups()
    mtz = _TZ_PREFIX_RE.match(rest)
    if mtz:
        ts = _parse_iso(date_s, time_s, frac, mtz.group(1))
        domain, message = _split_domain_message(mtz.group(2) or "")
        return ts, _classify_event(domain, message), message, ts is None
    m_bad = _BAD_TZ_PREFIX_RE.match(rest)
    domain, message = _split_domain_message(m_bad.group(1) if m_bad else rest)
    kind = _classify_event(domain, message)
    return None if kind == "other" else (None, kind, message, True)


def _parse_power(message: str) -> tuple[str | None, int | None, bool]:
    has_batt = bool(_USING_BATT_RE.search(message))
    has_ac = bool(_USING_AC_RE.search(message))
    power = "ambiguous" if (has_batt and has_ac) else ("ac" if has_ac else ("batt" if has_batt else None))

    charges: set[int] = set()
    bad_charge = False
    for m in _CHARGE_RE.finditer(message):
        raw = m.group(1)
        if raw.startswith("-") or len(raw) > 3 or int(raw) > 100:
            bad_charge = True
        else:
            charges.add(int(raw))

    if len(charges) > 1:
        bad_charge = True
    charge = next(iter(charges)) if len(charges) == 1 and not bad_charge else None
    return power, charge, (power == "ambiguous" or bad_charge)


def _apply_power(
    reasons: set[str],
    power: str | None,
    charge: int | None,
    ambiguous: bool,
    *,
    require_battery: bool,
) -> None:
    if ambiguous:
        reasons.add("ambiguous")
    if power in {"ac", "ambiguous"}:
        reasons.add("ac_power")
    elif require_battery and (power != "batt" or charge is None):
        reasons.add("missing_battery_data")


def analyze(text: str) -> dict[str, object]:
    counts: dict[str, int] = {
        "input_lines": 0,
        "sleep_events": 0,
        "dark_wake_events": 0,
        "wake_events": 0,
        "reboot_events": 0,
        "valid_sessions": 0,
        "rejected_sessions": 0,
        "ignored_lines": 0,
    }
    categories: dict[str, int] = {key: 0 for key in CATEGORY_KEYS}
    sessions: list[dict[str, int | float]] = []

    active: _PendingSession | None = None
    last_closed_ts: datetime | None = None

    def reject_active(extra_reason: str | None = None) -> None:
        nonlocal active
        if active is None:
            return
        if extra_reason is not None:
            active.reasons.add(extra_reason)
        counts["rejected_sessions"] += 1
        for reason in sorted(active.reasons):
            categories[reason] += 1
        active = None

    def advance_ts(sess: _PendingSession, ts: datetime) -> None:
        if ts < sess.last_ts:
            sess.reasons.add("time_anomaly")
        else:
            sess.last_ts = ts

    def record_charge(sess: _PendingSession, charge: int | None) -> None:
        if charge is not None:
            if sess.last_charge is not None and charge > sess.last_charge:
                sess.reasons.add("charge_increase")
            sess.last_charge = charge

    for raw_line in text.splitlines():
        counts["input_lines"] += 1
        parsed = _parse_line(raw_line)
        if parsed is None:
            counts["ignored_lines"] += 1
            continue
        ts, kind, message, malformed_time = parsed

        if malformed_time:
            if kind == "other":
                if active is not None:
                    active.reasons.add("time_anomaly")
                else:
                    counts["ignored_lines"] += 1
            elif active is not None:
                active.reasons.add("time_anomaly")
                if kind == "wake":
                    reject_active()
                elif kind == "sleep":
                    if active.in_dark_wake and _MAINTENANCE_SLEEP_MSG_RE.match(message):
                        active.in_dark_wake = False
                    else:
                        active.reasons.add("duplicate_sleep")
                elif kind == "reboot":
                    reject_active("cross_reboot")
            else:
                categories["time_anomaly"] += 1
            continue

        assert ts is not None
        if kind == "other":
            counts["ignored_lines"] += 1
            if active is not None and _USING_AC_RE.search(message):
                active.reasons.add("ac_power")
            continue

        counts[f"{kind}_events"] += 1
        if kind == "reboot":
            if active is not None:
                if ts < active.last_ts:
                    active.reasons.add("time_anomaly")
                reject_active("cross_reboot")
            last_closed_ts = None
            continue

        power, charge, ambiguous = _parse_power(message)
        if kind == "sleep":
            if active is not None:
                if active.in_dark_wake and _MAINTENANCE_SLEEP_MSG_RE.match(message):
                    active.in_dark_wake = False
                    advance_ts(active, ts)
                    _apply_power(active.reasons, power, charge, ambiguous, require_battery=False)
                    record_charge(active, charge)
                    continue
                advance_ts(active, ts)
                active.reasons.add("duplicate_sleep")
                _apply_power(active.reasons, power, charge, ambiguous, require_battery=False)
                continue
            reasons: set[str] = set()
            if last_closed_ts is not None and ts < last_closed_ts:
                reasons.add("time_anomaly")
            _apply_power(reasons, power, charge, ambiguous, require_battery=True)
            active = _PendingSession(ts, ts, charge, charge, reasons=reasons)
            continue

        if active is None:
            categories["missing_sleep"] += 1
            continue

        if kind == "dark_wake":
            active.dark_wake_count += 1
            active.in_dark_wake = True
            advance_ts(active, ts)
            _apply_power(active.reasons, power, charge, ambiguous, require_battery=False)
            record_charge(active, charge)
            continue

        duration_sec = (ts - active.start_ts).total_seconds()
        if ts < active.last_ts or duration_sec <= 0 or duration_sec > MAX_DURATION_SECONDS:
            active.reasons.add("time_anomaly")
        _apply_power(active.reasons, power, charge, ambiguous, require_battery=True)
        if charge is not None and any(
            prev is not None and charge > prev for prev in (active.start_charge, active.last_charge)
        ):
            active.reasons.add("charge_increase")

        closed_anchor = max(ts, active.last_ts)
        last_closed_ts = closed_anchor if last_closed_ts is None else max(last_closed_ts, closed_anchor)

        if active.reasons:
            reject_active()
            continue

        assert active.start_charge is not None and charge is not None
        drain_pct = active.start_charge - charge
        sessions.append({
            "duration_seconds": _num(duration_sec),
            "dark_wake_count": active.dark_wake_count,
            "battery_drain_pct": drain_pct,
            "drain_pct_per_hour": round(drain_pct / (duration_sec / 3600.0), 4),
        })
        counts["valid_sessions"] += 1
        active = None

    if active is not None:
        reject_active("missing_wake")

    total_dur = sum(float(s["duration_seconds"]) for s in sessions)
    total_dw = sum(int(s["dark_wake_count"]) for s in sessions)
    total_drain = sum(int(s["battery_drain_pct"]) for s in sessions)
    has_valid = counts["valid_sessions"] > 0

    return {
        "schema_version": 1,
        "source": "pmset_log_stdin",
        "status": "measured_unverified" if has_valid else "no_valid_samples",
        "pass_verdict": None,
        "hardware_verified": False,
        "counts": counts,
        "rejected_categories": categories,
        "sessions": sessions,
        "summary": {
            "total_duration_seconds": _num(total_dur) if has_valid else 0,
            "total_dark_wake_count": total_dw,
            "total_battery_drain_pct": total_drain,
            "weighted_drain_pct_per_hour": round(total_drain / (total_dur / 3600.0), 4) if total_dur > 0 else None,
        },
        "limitations": {
            **LIMITATIONS,
            "does_not_prove": list(LIMITATIONS["does_not_prove"]),
        },
    }


def main(argv: list[str] | None = None, stdin: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only macOS `pmset -g log` stdin parser for sleep-drain evidence "
            "(redacted JSON only; never invokes pmset or grants an automatic pass)."
        )
    )
    parser.parse_args(argv)
    stream = sys.stdin if stdin is None else stdin
    result = analyze(stream.read())
    print(json.dumps(result, indent=2))
    return 0 if result["counts"]["valid_sessions"] > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
