#!/usr/bin/env python3
"""Run standalone suites in isolated processes, with the local workspace gate outside CI."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
TESTS = REPO / "tests"
SUITE_TIMEOUT = 60


def suites(ci: bool, full: bool):
    # Keep the SSDT check in both environments.
    scripts = sorted(TESTS.glob("test_*.sh"))
    python = sorted(TESTS.glob("test_*.py"))
    gpio = TESTS / "test_voodoogpio_mtl.py"
    if not scripts or gpio not in python:
        raise SystemExit("Missing shell tests or GPIO suite")
    for path in scripts + python:
        cmd = ["bash" if path.suffix == ".sh" else sys.executable, str(path)]
        if path == gpio:
            cmd.extend(["--ssdt", str(REPO / "efi/reference/OC/ACPI/SSDT-TPDX.aml")])
        yield path.name, cmd
    if not ci:
        cmd = ["bash", str(REPO / "platform/tools/check-workspace.sh")]
        if full:
            cmd.append("--full")
        yield "workspace-gate", cmd


def run(suite):
    name, cmd = suite
    start = time.perf_counter()
    with subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace", start_new_session=True) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=SUITE_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            # Shell suites spawn children that may still hold both pipes open.
            # Kill the entire group and use the partial output without another read.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            return name, time.perf_counter() - start, exc
        result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    return name, time.perf_counter() - start, result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ci", action="store_true", help="omit local workspace checks")
    mode.add_argument("--full", action="store_true", help="also verify vendor hashes")
    args = parser.parse_args(argv)
    os.environ["HACKINTOSH_ROOT"] = str(Path(os.getenv("HACKINTOSH_ROOT") or REPO.parent).resolve())
    jobs = list(suites(args.ci, args.full))
    start = time.perf_counter()
    failed = 0
    with ThreadPoolExecutor(max_workers=min(12, os.cpu_count() or 4)) as pool:
        for name, duration, result in pool.map(run, jobs):
            if isinstance(result, subprocess.TimeoutExpired):
                failed += 1
                print(f"[TIMEOUT FAIL] {name} ({duration:.2f}s, limit={SUITE_TIMEOUT}s)", file=sys.stderr)
                for stream in (result.stdout, result.stderr):
                    if stream:
                        print(stream.decode(errors="replace"), file=sys.stderr)
            elif result.returncode:
                failed += 1
                print(f"[FAIL] {name} ({duration:.2f}s, rc={result.returncode})", file=sys.stderr)
                print(result.stdout, result.stderr, sep="\n", file=sys.stderr)
            else:
                last = result.stdout.strip().splitlines() or ["OK"]
                print(f"[PASS] {name} ({duration:.2f}s) {last[-1]}")
    total = len(jobs)
    status = "FAILED:" if failed else "All"
    print(f"=== {status} {total - failed}/{total} suites passed in {time.perf_counter() - start:.2f}s ===")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
