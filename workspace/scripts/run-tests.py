#!/usr/bin/env python3
"""Parallel test orchestrator for FLMH-XX-PCB workspace.

Runs all 11 shell suites via subprocesses concurrently with all 9 Python suites
isolated in pre-warmed forked workers (on POSIX before any threads start),
a local superset of .github/workflows/lint-and-test.yml (CI skips the workspace gate
and runs the nvmtl suite with --ci).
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

# Lives in <repo>/workspace/scripts; the workspace root is the repo's parent unless HACKINTOSH_ROOT says otherwise.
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
            rc = mod.main(argv) if argv is not None else mod.main()
            code = int(rc or 0)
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
        REPO / "macos",
        REPO / "ci_wifi_repo",
        REPO / "acpi/custom",
        REPO / "macos/modules/power",
        REPO / "macos/modules/metal-renderfix",
        REPO / "macos/modules/touchpad/voodoogpio-mtl",
    ):
        s = str(d)
        if s not in sys.path:
            sys.path.insert(0, s)

    shell_suites = [
        ("gpu-boot-fuse", ["bash", str(REPO / "macos/test_gpu_boot_fuse.sh")]),
        ("macos-dev-deploy", ["bash", str(REPO / "macos/test_macos_dev_deploy.sh")]),
        ("setup-all", ["bash", str(REPO / "macos/test_setup_all.sh")]),
        ("perf-kpi", ["bash", str(REPO / "macos/test_perf_kpi.sh")]),
        ("smooth", ["bash", str(REPO / "macos/test_smooth.sh")]),
        ("xemtl-swap", ["bash", str(REPO / "macos/test_xemtl_swap.sh")]),
        ("m4a2-bootguard", ["bash", str(REPO / "macos/test_m4a2_bootguard.sh")]),
        ("stage-s0ix-usb", ["bash", str(REPO / "macos/test_stage_s0ix_usb.sh")]),
        ("clamshell-sleepd", ["bash", str(REPO / "macos/test_clamshell_sleepd.sh")]),
        ("workspace-gate", ["bash", str(ROOT / "scripts/check-workspace.sh"), *(["--full"] if full else [])]),
        ("touchpad-ptp", ["bash", str(REPO / "macos/modules/touchpad/test_ptp_30b_layout.sh")]),
    ]
    py_specs: list[tuple[str, Path, list[str] | None]] = [
        (
            "voodoogpio-mtl",
            REPO / "macos/modules/touchpad/voodoogpio-mtl/test_voodoogpio_mtl.py",
            ["--ssdt", str(REPO / "efi_reference/OC/ACPI/SSDT-TPDX.aml")],
        ),
        ("nvmtl-0004..0021", REPO / "macos/modules/metal-renderfix/test_nvmtl.py", []),
        ("ci-builders", REPO / "ci_wifi_repo/test_builders.py", None),
        ("upstream-watch", REPO / "tools/test_upstream_watch.py", None),
        ("bug-properties", REPO / "macos/test_bug_properties.py", None),
        ("check-invariants", REPO / "macos/test_check_invariants.py", None),
        ("nmtrust", REPO / "macos/test_nmtrust.py", None),
        ("cpufriend-madt", REPO / "macos/modules/power/test_cpufriend_flmh.py", None),
        ("hybridpm", REPO / "macos/modules/power/hybridpm/test_hybridpm.py", None),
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
