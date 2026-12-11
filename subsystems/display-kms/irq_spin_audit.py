#!/usr/bin/env python3
"""Static audit for XeGfx interrupt-off long-spin hotspots.

Scans active patch slices / source trees for `spin_lock_irqsave`, `spin_lock_irq`, `local_irq_save`,
`local_irq_disable`, `udelay`, `mdelay` and flags a critical hotspot when an IRQ-off lock is followed within
30 lines by a delay or a bounded wait loop.  The report is deterministic JSON/text for CI regression.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_ROOTS = (
    ROOT / "subsystems/display-kms/patches/slices",
    ROOT / "subsystems/acpi/sources",
    ROOT / "subsystems/input/touchpad",
)
PATTERNS = (
    (re.compile(r"\bspin_lock_irqsave\b"), "irqsave-lock", "high"),
    (re.compile(r"\bspin_lock_irq\b"), "irq-lock", "high"),
    (re.compile(r"\blocal_irq_save\b"), "local-irq-save", "high"),
    (re.compile(r"\blocal_irq_disable\b"), "local-irq-disable", "high"),
    (re.compile(r"\budelay\s*\("), "udelay", "medium"),
    (re.compile(r"\bmdelay\s*\("), "mdelay", "medium"),
    (re.compile(r"\bcpu_relax\s*\("), "cpu-relax", "medium"),
)
WAIT = re.compile(r"\b(udelay|mdelay|msleep|schedule_timeout|cpu_relax)\s*\(")
POLL = re.compile(r"\bwhile\s*\(")
UNLOCK = re.compile(r"\b(spin_unlock_irqrestore|local_irq_restore|local_irq_enable)\b")


class AuditError(RuntimeError):
    pass


def _lines(path: pathlib.Path) -> list[tuple[int, str]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise AuditError(f"cannot read {path}: {exc}") from exc
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if path.suffix == ".patch":
            if line.startswith("+") and not line.startswith("+++"):
                out.append((n, line[1:]))
        else:
            out.append((n, line))
    return out


def scan_file(path: pathlib.Path) -> list[dict]:
    lines = _lines(path)
    findings = []
    for n, line in lines:
        is_lock = any(rx.search(line) and risk == "high" for rx, _cat, risk in PATTERNS)
        long_wait = False
        if is_lock:
            for n2, line2 in lines:
                if n2 < n:
                    continue
                if n2 - n > 30 or UNLOCK.search(line2):
                    break
                if WAIT.search(line2):
                    long_wait = True
                elif POLL.search(line2):
                    # A while loop is a wait loop only when the loop body actually polls/relaxes/delays.
                    for n3, line3 in lines:
                        if n3 <= n2:
                            continue
                        if n3 - n2 > 10 or UNLOCK.search(line3):
                            break
                        if WAIT.search(line3):
                            long_wait = True
                            break
        for rx, category, risk in PATTERNS:
            if rx.search(line):
                findings.append({"file": str(path), "line": n, "category": category,
                                 "risk": "critical" if (risk == "high" and long_wait) or
                                         (category == "cpu-relax" and long_wait) else risk,
                                 "long_wait": long_wait and (risk == "high" or category == "cpu-relax"),
                                 "text": line.strip()[:240]})
        if is_lock and long_wait and not any(f["line"] == n and f["category"].endswith("lock") for f in findings):
            findings.append({"file": str(path), "line": n, "category": "irq-off-wait",
                             "risk": "critical", "long_wait": True, "text": line.strip()[:240]})
    return findings


def audit(roots: list[pathlib.Path]) -> dict:
    findings = []
    files = 0
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix in {".patch", ".c", ".h", ".cpp", ".m", ".dsl"}:
                files += 1
                findings.extend(scan_file(path))
    summary = {"files": files, "findings": len(findings),
               "high": sum(1 for f in findings if f["risk"] == "high"),
               "medium": sum(1 for f in findings if f["risk"] == "medium"),
               "critical": sum(1 for f in findings if f["risk"] == "critical")}
    return {"roots": [str(r) for r in roots], "summary": summary, "findings": findings}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=pathlib.Path, action="append", help="directory to scan (repeatable)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="exit 1 when a critical IRQ-off long wait exists")
    args = ap.parse_args(argv)
    roots = args.root or list(DEFAULT_ROOTS)
    try:
        report = audit(roots)
    except AuditError as exc:
        print(f"irq_spin_audit: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        s = report["summary"]
        print(f"IRQ-spin audit: {s['files']} files, {s['findings']} findings "
              f"(high={s['high']}, medium={s['medium']}, critical={s['critical']})")
        for f in report["findings"]:
            print(f"  [{f['risk']}] {f['file']}:{f['line']} {f['category']}: {f['text']}")
    if args.strict and report["summary"]["critical"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
