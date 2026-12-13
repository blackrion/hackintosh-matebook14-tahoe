#!/usr/bin/env python3
"""Parallel test orchestrator for FLMH-XX-PCB workspace.

Runs all 11 shell suites via subprocesses concurrently with all 9 Python suites
isolated in pre-warmed forked workers (on POSIX before any threads start),
a local superset of .github/workflows/lint-and-test.yml (CI skips the workspace gate
and runs the KMS/XeMTL suite).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

# Lives in <repo>/platform/tools; the workspace root is the repo's parent unless HACKINTOSH_ROOT says otherwise.
REPO = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ.get("HACKINTOSH_ROOT") or REPO.parent).resolve()


def run_cmd_suite(name: str, cmd: list[str], env: dict[str, str]) -> tuple[str, int, float, str, str]:
    t0 = time.perf_counter()
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    return name, p.returncode, time.perf_counter() - t0, p.stdout, p.stderr


def load_py_module(mod_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _spawn_forked_py_suite(
    name: str, idx: int, path: Path, argv: list[str] | None
) -> tuple[str, int, int, int, float]:
    """Fork an isolated child (must be called before any threads exist)."""
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    t0 = time.perf_counter()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(out_r)
            os.close(err_r)
            os.dup2(out_w, 1)
            os.dup2(err_w, 2)
            os.close(out_w)
            os.close(err_w)
            sys.stdout = io.TextIOWrapper(os.fdopen(1, "wb", closefd=False), encoding="utf-8", line_buffering=True)
            sys.stderr = io.TextIOWrapper(os.fdopen(2, "wb", closefd=False), encoding="utf-8", line_buffering=True)
            mod = load_py_module(f"_flmh_suite_{idx}", path)
            if hasattr(mod, "main"):
                rc = mod.main(argv) if argv is not None else mod.main()
                code = int(rc or 0)
            else:
                # standalone script with only an `if __name__` block: execute it as a child
                cp = subprocess.run([sys.executable, str(path), *(argv or [])], check=False)
                code = cp.returncode
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
            if code != 0 and not isinstance(exc.code, int) and exc.code:
                print(str(exc.code), file=sys.stderr)
        except BaseException:
            traceback.print_exc(file=sys.stderr)
            code = 1
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except BaseException:
                pass
        os._exit(code)
    os.close(out_w)
    os.close(err_w)
    return name, pid, out_r, err_r, t0


def _read_fd(fd: int) -> str:
    chunks: list[bytes] = []
    try:
        while True:
            data = os.read(fd, 65536)
            if not data:
                break
            chunks.append(data)
    finally:
        os.close(fd)
    return b"".join(chunks).decode("utf-8", errors="replace")


def _collect_forked_suite(name: str, pid: int, out_r: int, err_r: int, t0: float) -> tuple[str, int, float, str, str]:
    with ThreadPoolExecutor(max_workers=2) as io_pool:
        f_out = io_pool.submit(_read_fd, out_r)
        f_err = io_pool.submit(_read_fd, err_r)
        out = f_out.result()
        err = f_err.result()
    _, status = os.waitpid(pid, 0)
    rc = os.waitstatus_to_exitcode(status)
    return name, rc, time.perf_counter() - t0, out, err


def main(argv: list[str]) -> int:
    full = "--full" in argv
    os.environ["HACKINTOSH_ROOT"] = str(ROOT)
    env = dict(os.environ)

    # Pre-seed sys.path once before forking so children inherit it with zero overhead
    for d in (
        REPO / "tests",
        REPO / "platform/tools",
        REPO / "subsystems/wireless",
        REPO / "subsystems/graphics-metal",
        REPO / "subsystems/media",
        REPO / "subsystems/power-s0ix",
        REPO / "subsystems/security",
        REPO / "subsystems/acpi/sources",
        REPO / "subsystems/cpu-pm",
        REPO / "subsystems/display-kms/builders",
        REPO / "subsystems/input/touchpad",
        REPO / "subsystems/input/touchpad/voodoogpio-mtl",
    ):
        s = str(d)
        if s not in sys.path:
            sys.path.insert(0, s)

    shell_suites = [
        ("macos-dev-deploy", ["bash", str(REPO / "tests/test_macos_dev_deploy.sh")]),
        ("perf-kpi", ["bash", str(REPO / "tests/test_perf_kpi.sh")]),
        ("smooth", ["bash", str(REPO / "tests/test_smooth.sh")]),
        ("xemtl-swap", ["bash", str(REPO / "tests/test_xemtl_swap.sh")]),
        ("m4a2-bootguard", ["bash", str(REPO / "tests/test_m4a2_bootguard.sh")]),
        ("stage-s0ix-usb", ["bash", str(REPO / "tests/test_stage_s0ix_usb.sh")]),
        ("workspace-gate", ["bash", str(REPO / "platform/tools/check-workspace.sh"), *(["--full"] if full else [])]),
        ("touchpad-ptp", ["bash", str(REPO / "tests/test_ptp_30b_layout.sh")]),
    ]
    py_specs: list[tuple[str, Path, list[str] | None]] = [
        (
            "voodoogpio-mtl",
            REPO / "tests/test_voodoogpio_mtl.py",
            ["--ssdt", str(REPO / "efi/reference/OC/ACPI/SSDT-TPDX.aml")],
        ),
        ("kms-xemtl", REPO / "tests/test_kms_xemtl.py", []),
        ("board-config", REPO / "tests/test_board_config.py", None),
        ("patch-slices", REPO / "tests/test_patch_slices.py", None),
        ("xemtl-qos", REPO / "tests/test_xemtl_qos.py", None),
        ("foz-bake", REPO / "tests/test_foz_bake.py", None),
        ("oled-guard", REPO / "tests/test_oled_guard.py", None),
        ("edo142-icc", REPO / "tests/test_edo142_icc.py", None),
        ("platform-ec", REPO / "tests/test_platform_ec.py", None),
        ("dual-boot-sync", REPO / "tests/test_dual_boot_sync.py", None),
        ("flmh-golden", REPO / "tests/test_flmh_golden.py", None),
        ("x2apic-madt", REPO / "tests/test_x2apic_madt.py", None),
        ("irq-spin-audit", REPO / "tests/test_irq_spin_audit.py", None),
        ("lab-slots", REPO / "tests/test_lab_slots.py", None),
        ("ci-builders", REPO / "tests/test_builders_ci.py", None),
        ("upstream-watch", REPO / "tests/test_upstream_watch.py", None),
        ("bug-properties", REPO / "tests/test_bug_properties.py", None),
        ("check-invariants", REPO / "tests/test_check_invariants.py", None),
        ("nmtrust", REPO / "tests/test_nmtrust.py", None),
        ("cpufriend-madt", REPO / "tests/test_cpufriend_flmh.py", None),
        ("hybridpm", REPO / "tests/test_hybridpm.py", None),
        ("builders-stack", REPO / "tests/test_builders_stack.py", None),
        ("tahoe-abi", REPO / "tests/test_check_tahoe_abi.py", None),
        ("upstream-canary", REPO / "tests/test_upstream_canary.py", None),
        ("flmh", REPO / "tests/test_flmh.py", None),
    ]

    t0 = time.perf_counter()
    failed = 0
    total_suites = len(shell_suites) + len(py_specs)

    # Fork Python suites FIRST while single-threaded (safe on macOS, zero GIL contention, isolated stdio/env)
    forked: list[tuple[str, int, int, int, float]] = []
    if hasattr(os, "fork"):
        sys.stdout.flush()
        sys.stderr.flush()
        for idx, (n, path, py_argv) in enumerate(py_specs):
            forked.append(_spawn_forked_py_suite(n, idx, path, py_argv))

    with ThreadPoolExecutor(max_workers=total_suites) as pool:
        futs = [pool.submit(run_cmd_suite, n, c, env) for n, c in shell_suites]
        if forked:
            for item in forked:
                futs.append(pool.submit(_collect_forked_suite, *item))
        else:
            for n, path, py_argv in py_specs:
                cmd = [sys.executable, str(path), *(py_argv or [])]
                futs.append(pool.submit(run_cmd_suite, n, cmd, env))

        results = [f.result() for f in futs]

    for name, rc, dt, out, err in results:
        if rc != 0:
            failed += 1
            print(f"[FAIL] {name} ({dt:.2f}s, rc={rc})", file=sys.stderr)
            if out.strip():
                print(out.strip(), file=sys.stderr)
            if err.strip():
                print(err.strip(), file=sys.stderr)
        else:
            last = [ln for ln in out.splitlines() if ln.strip()][-1] if out.strip() else "OK"
            print(f"[PASS] {name:<18} ({dt:.2f}s) {last}")
    total = time.perf_counter() - t0
    if failed:
        print(f"=== FAILED: {total_suites - failed}/{total_suites} suites passed ({failed} failed) in {total:.2f}s ===", file=sys.stderr)
        return 1
    print(f"=== All {total_suites}/{total_suites} suites passed in {total:.2f}s ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
