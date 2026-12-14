#!/usr/bin/env python3
"""Safe dry-run/run wrapper for the synthetic OpenGL indexed draw probe."""
from __future__ import annotations

import argparse, json, os, re, subprocess, tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC_REL = "subsystems/graphics-metal/indexed_draw_probe.c"
SRC = REPO / SRC_REL
CASES = ("elements", "range", "range-offset", "range-refresh")
CASE_TIMEOUT_S = 12
COMPILE_PREFIX = ("xcrun", "clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-framework", "OpenGL")
PGREP_CMD = ("/usr/bin/pgrep", "-x", "WindowServer")
SYSCTL_KEYS = (
    "debug.xegfxaccel_surface_gpu_timeouts",
    "debug.xegfxaccel_iop_xe_mark_timeouts",
    "debug.xegfxaccel_iop_xe_snap_timeouts",
)
SYSCTL_CMD = ("/usr/sbin/sysctl", "-n", *SYSCTL_KEYS)
SCOPE_NOTE = "Synthetic OpenGL indexed draw check only; does not prove WPS passes."
STAGE_RE = re.compile(r"[a-z0-9_]{1,40}")


def _is_uint(s: str) -> bool:
    return bool(s) and s.isascii() and s.isdigit()


def probe_health(runner=subprocess.run) -> dict[str, object] | None:
    try:
        pg = runner(list(PGREP_CMD), capture_output=True, text=True, timeout=5, check=False)
        pids = [ln.strip() for ln in (pg.stdout or "").splitlines() if ln.strip()]
        if pg.returncode != 0 or not pids or not all(_is_uint(p) and int(p) > 0 for p in pids):
            return None
        sc = runner(list(SYSCTL_CMD), capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    vals = [ln.strip() for ln in (sc.stdout or "").splitlines()]
    if sc.returncode != 0 or len(vals) != len(SYSCTL_KEYS) or not all(_is_uint(v) for v in vals):
        return None
    return {"windowserver_pids": sorted(int(p) for p in pids), "timeouts": dict(zip(SYSCTL_KEYS, map(int, vals)))}


def compile_probe(src: Path, out_bin: Path, runner=subprocess.run) -> tuple[bool, str | None]:
    try:
        p = runner([*COMPILE_PREFIX, str(src), "-o", str(out_bin)], capture_output=True, text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired:
        return False, "compile_timeout"
    except OSError:
        return False, "compile_failed"
    if p.returncode != 0:
        return False, "compile_failed"
    if out_bin.exists():
        os.chmod(out_bin, 0o700)
    return True, None


def _parse_json_line(case: str, stdout: str) -> dict[str, object] | None:
    lines = (stdout or "").splitlines()
    if len(lines) != 1:
        return None
    try:
        raw = json.loads(lines[0])
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict) or type(raw.get("case")) is not str or raw.get("case") != case:
        return None
    return raw


def _safe_stage(val: object) -> str | None:
    return val if type(val) is str and STAGE_RE.fullmatch(val) is not None else None


def _parse_nonzero_diag(case: str, stdout: str) -> dict[str, object]:
    raw = _parse_json_line(case, stdout)
    if raw is None:
        return {}
    diag: dict[str, object] = {}
    st = _safe_stage(raw.get("stage"))
    if st is not None:
        diag["stage"] = st
    err = raw.get("gl_error")
    if type(err) is int and 0 <= err <= 0xFFFFFFFF:
        diag["gl_error"] = err
    return diag


def _parse_case(case: str, stdout: str) -> tuple[str, str | None, dict[str, object]]:
    raw = _parse_json_line(case, stdout)
    if raw is None:
        return "failed", "invalid_output", {}
    ok, st, err, agl, xem = (raw.get(k) for k in ("ok", "stage", "gl_error", "apple_gl_loaded", "xemtl_count"))
    safe_st = _safe_stage(st)
    if (type(ok) is not bool or safe_st is None or type(err) is not int or not (0 <= err <= 0xFFFFFFFF)
            or type(agl) is not bool or type(xem) is not int or xem < 0):
        return "failed", "invalid_output", {}
    f: dict[str, object] = {"ok": ok, "stage": safe_st, "gl_error": err, "apple_gl_loaded": agl, "xemtl_count": xem}
    if not ok or safe_st != "done" or err != 0:
        return "failed", "probe_failed", f
    return ("passed", None, f) if (agl and xem == 1) else ("unverified", "image_unverified", f)


def build_plan() -> dict[str, object]:
    return {
        "mode": "plan", "executed": False, "scope": "synthetic_indexed_draw_only",
        "wps_verified": False, "note": SCOPE_NOTE, "source": SRC_REL,
        "compile_cmd": [*COMPILE_PREFIX, SRC_REL, "-o", "<private-temp>/indexed_draw_probe"],
        "cases": list(CASES), "timeout_s": CASE_TIMEOUT_S,
        "health_checks": {"windowserver": list(PGREP_CMD), "sysctl": list(SYSCTL_CMD)},
    }


def run_suite(runner=subprocess.run, src: Path = SRC) -> tuple[int, dict[str, object]]:
    results: list[dict[str, object]] = []
    rep: dict[str, object] = {
        "mode": "run", "executed": False, "scope": "synthetic_indexed_draw_only",
        "wps_verified": False, "note": SCOPE_NOTE, "source": SRC_REL,
        "status": "failed", "ok": False, "reason": None, "health_before": None, "health_after": None, "results": results,
    }
    def stop(reason: str, status: str = "failed") -> tuple[int, dict[str, object]]:
        rep["status"], rep["reason"] = status, reason
        return 1, rep
    if not src.is_file():
        return stop("source_missing")
    before = probe_health(runner)
    rep["health_before"] = before
    if before is None:
        return stop("health_missing")
    with tempfile.TemporaryDirectory(prefix="flmh-indexed-draw-") as td:
        os.chmod(td, 0o700)
        bin_path = Path(td) / "indexed_draw_probe"
        ok_cc, cc_reason = compile_probe(src, bin_path, runner)
        if not ok_cc:
            return stop(cc_reason or "compile_failed")
        for case in CASES:
            rep["executed"] = True
            try:
                p = runner([str(bin_path), case], capture_output=True, text=True, timeout=CASE_TIMEOUT_S, check=False)
            except (subprocess.TimeoutExpired, OSError) as exc:
                r = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "exec_failed"
                results.append({"case": case, "status": "failed", "reason": r})
                return stop(r)
            if p.returncode != 0:
                r = "signal" if p.returncode < 0 else "nonzero_exit"
                k = ("signal", -p.returncode) if p.returncode < 0 else ("rc", p.returncode)
                entry_nz: dict[str, object] = {"case": case, "status": "failed", "reason": r, k[0]: k[1], **_parse_nonzero_diag(case, p.stdout)}
                results.append(entry_nz)
                return stop(r)
            st, reason, fields = _parse_case(case, p.stdout)
            entry: dict[str, object] = {"case": case, "status": st, "rc": 0, **fields}
            if reason is not None:
                entry["reason"] = reason
            results.append(entry)
            if st == "failed":
                return stop(reason or "invalid_output")
            after = probe_health(runner)
            rep["health_after"] = after
            if after is None or after != before:
                return stop("health_missing" if after is None else "health_changed")
            if st == "unverified":
                return stop(reason or "image_unverified", status="unverified")
    rep["status"], rep["ok"] = "passed", True
    return 0, rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="indexed_draw.py", allow_abbrev=False, description="Synthetic OpenGL indexed draw probe.")
    ap.add_argument("--run", action="store_true", help="Compile and execute synthetic cases.")
    rc, payload = run_suite() if ap.parse_args(argv).run else (0, build_plan())
    print(json.dumps(payload, sort_keys=True))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
