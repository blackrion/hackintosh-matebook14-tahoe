#!/usr/bin/env python3
"""Run independent shell and Python suites in parallel."""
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
SUITE_TIMEOUT = 120

def suites():
    paths = sorted(TESTS.glob("test_*.sh")) + sorted(TESTS.glob("test_*.py"))
    gpio = TESTS / "test_voodoogpio_mtl.py"
    if gpio not in paths or not any(p.suffix == ".sh" for p in paths):
        raise SystemExit("Missing shell tests or GPIO suite")
    for path in paths:
        cmd = ["bash" if path.suffix == ".sh" else sys.executable, str(path)]
        if path == gpio:
            cmd.extend(["--ssdt", str(REPO / "efi/reference/OC/ACPI/SSDT-TPDX.aml")])
        yield path.name, cmd

def run(suite):
    name, cmd = suite
    start = time.perf_counter()
    with subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace", start_new_session=True) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=SUITE_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            # Children can hold the output pipes open after a timeout.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            return name, time.perf_counter() - start, exc
        result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    return name, time.perf_counter() - start, result

def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ci", action="store_true", help="same suites as local runs")
    parser.parse_args(argv)
    os.environ["HACKINTOSH_ROOT"] = str(Path(os.getenv("HACKINTOSH_ROOT") or REPO.parent).resolve())
    jobs = list(suites())
    start = time.perf_counter()
    failed = 0
    with ThreadPoolExecutor(max_workers=min(12, os.cpu_count() or 4)) as pool:
        for name, duration, result in pool.map(run, jobs):
            timeout = isinstance(result, subprocess.TimeoutExpired)
            if not timeout and not result.returncode:
                last = result.stdout.strip().splitlines() or ["OK"]
                print(f"[PASS] {name} ({duration:.2f}s) {last[-1]}")
                continue
            failed += 1
            label = "TIMEOUT FAIL" if timeout else "FAIL"
            reason = f"limit={SUITE_TIMEOUT}s" if timeout else f"rc={result.returncode}"
            print(f"[{label}] {name} ({duration:.2f}s, {reason})", file=sys.stderr)
            for stream in (result.stdout, result.stderr):
                if stream:
                    print(stream.decode(errors="replace") if isinstance(stream, bytes) else stream, file=sys.stderr)
    total = len(jobs)
    status = "FAILED:" if failed else "All"
    print(f"=== {status} {total - failed}/{total} suites passed in {time.perf_counter() - start:.2f}s ===")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
