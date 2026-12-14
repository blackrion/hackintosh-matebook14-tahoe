#!/usr/bin/env python3
"""Headless public VideoToolbox/IOSurface pixel-transfer diagnostic CLI."""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import tempfile
from typing import Any, Callable

REPO = pathlib.Path(__file__).resolve().parents[2]
PROBE_SRC = REPO / "subsystems/media/pixel_transfer_probe.c"
CASES = ("bgra-copy", "bgra-scale", "nv12-scale", "p010-scale", "nv12-upscale")
SYSCTL_KEYS = (
    "debug.xegfxaccel_surface_gpu_timeouts",
    "debug.xegfxaccel_iop_xe_mark_timeouts",
    "debug.xegfxaccel_iop_xe_snap_timeouts",
)
FRAMEWORKS = ("CoreFoundation", "CoreVideo", "IOSurface", "VideoToolbox")
CASE_TIMEOUT_SEC = 12
SAFE_STAGE_RE = re.compile(r"\A[A-Za-z0-9._:-]{1,64}\Z")
PROBE_SCHEMA = (("case", str), ("ok", bool), ("stage", str), ("status", int), ("apple_gva_loaded", bool), ("xemtl_loaded", bool))
SCOPE_NOTE = "Public CoreVideo/IOSurface/VideoToolbox API only; private AppleGVA paths are NOT covered."


def _read_int(cmd: list[str], run_cmd: Callable[..., Any], positive: bool = False) -> int | None:
    try:
        p = run_cmd(cmd, capture_output=True, text=True, timeout=5, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    lines = [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]
    if p.returncode != 0 or len(lines) != 1 or not (lines[0].isascii() and lines[0].isdigit()):
        return None
    val = int(lines[0])
    return val if (val > 0 if positive else val >= 0) else None


def read_health(run_cmd: Callable[..., Any] = subprocess.run) -> tuple[dict[str, int] | None, str | None]:
    pid = _read_int(["/usr/bin/pgrep", "-x", "WindowServer"], run_cmd, positive=True)
    if pid is None:
        return None, "windowserver_pid_unavailable"
    snap: dict[str, int] = {"WindowServer_pid": pid}
    for key in SYSCTL_KEYS:
        val = _read_int(["/usr/sbin/sysctl", "-n", key], run_cmd)
        if val is None:
            return None, "sysctl_unavailable"
        snap[key] = val
    return snap, None


def compile_probe(dst_dir: pathlib.Path, run_cmd: Callable[..., Any] = subprocess.run) -> tuple[pathlib.Path | None, str | None, int | None]:
    if not PROBE_SRC.is_file():
        return None, "missing_probe_source", None
    out = dst_dir / "pixel_transfer_probe"
    cmd = ["xcrun", "clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", str(PROBE_SRC), "-o", str(out)]
    for fw in FRAMEWORKS:
        cmd.extend(["-framework", fw])
    try:
        p = run_cmd(cmd, capture_output=True, text=True, timeout=60, check=False)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, ("compile_timeout" if isinstance(exc, subprocess.TimeoutExpired) else "compile_exec_error"), None
    return (out, None, 0) if p.returncode == 0 else (None, "compile_failed", p.returncode)


def _parse_probe(stdout: str) -> dict[str, Any] | None:
    raw = stdout.rstrip("\r\n")
    if not raw or "\n" in raw or "\r" in raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or any(type(data.get(k)) is not t for k, t in PROBE_SCHEMA) or not data["stage"]:
        return None
    out = {k: data[k] for k, _ in PROBE_SCHEMA}
    out["stage"] = out["stage"] if SAFE_STAGE_RE.match(out["stage"]) else "<redacted>"
    return out


def run_case(bin_path: pathlib.Path, case: str, run_cmd: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    try:
        p = run_cmd([str(bin_path), case], capture_output=True, text=True, timeout=CASE_TIMEOUT_SEC, check=False)
    except (subprocess.TimeoutExpired, OSError) as exc:
        reason = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "exec_error"
        return {"case": case, "ok": False, "reason": reason, "returncode": None, "signal": None}
    rc, parsed = p.returncode, _parse_probe(p.stdout or "")
    rec: dict[str, Any] = {"case": case, "ok": False, "reason": "ok", "returncode": rc, "signal": -rc if rc < 0 else None}
    if parsed is not None:
        rec.update({k: parsed[k] for k in ("stage", "status", "apple_gva_loaded", "xemtl_loaded")})
    if rc < 0:
        rec["reason"] = "signal"
    elif rc != 0:
        rec["reason"] = "nonzero_exit"
    elif parsed is None:
        rec["reason"] = "invalid_output"
    elif parsed["case"] != case or parsed["ok"] is not True or parsed["status"] != 0 or parsed["stage"] != "done":
        rec["reason"] = "fake_success"
    else:
        rec["ok"] = True
    return rec


def execute(cases: tuple[str, ...], run_mode: bool, run_cmd: Callable[..., Any] = subprocess.run) -> tuple[int, dict[str, Any]]:
    summary: dict[str, Any] = {
        "mode": "run" if run_mode else "plan", "ok": True, "executed": False, "scope": "public_api_only",
        "private_gva_covered": False, "note": SCOPE_NOTE, "cases": list(cases),
        "timeout_sec": CASE_TIMEOUT_SEC, "health_checks": ["WindowServer_pid", *SYSCTL_KEYS], "results": [],
    }
    if not run_mode:
        return 0, summary
    with tempfile.TemporaryDirectory(prefix="flmh-pt-") as td:
        bin_path, cerr, crc = compile_probe(pathlib.Path(td), run_cmd=run_cmd)
        if cerr or bin_path is None:
            summary.update(ok=False, reason=cerr or "compile_failed", compile_rc=crc)
            return 1, summary
        baseline: dict[str, int] | None = None
        for case in cases:
            before, herr = read_health(run_cmd=run_cmd)
            if herr or before is None or (baseline is not None and before != baseline):
                reason = herr or ("health_unavailable" if before is None else "health_changed")
                pre: dict[str, Any] = {"case": case, "ok": False, "reason": reason, "phase": "pre"}
                if baseline is not None and before is not None and before != baseline:
                    pre["changed"] = sorted(k for k in baseline if before[k] != baseline[k])
                summary["results"].append(pre)
                summary.update(ok=False, reason=reason, stopped_early=True)
                return 1, summary
            baseline = before
            summary["executed"] = True
            rec = run_case(bin_path, case, run_cmd=run_cmd)
            after, aerr = read_health(run_cmd=run_cmd)
            if aerr or after is None:
                rec["post_health"] = aerr or "health_unavailable"
                if rec["ok"]:
                    rec["ok"], rec["reason"] = False, rec["post_health"]
            elif after != before:
                rec.update(post_health="changed", changed=sorted(k for k in before if after[k] != before[k]))
                if rec["ok"]:
                    rec["ok"], rec["reason"] = False, "health_changed"
            else:
                rec["post_health"] = "unchanged"
            summary["results"].append(rec)
            if not rec["ok"]:
                summary.update(ok=False, reason=rec["reason"], stopped_early=True)
                return 1, summary
    summary.update(reason="ok", stopped_early=False)
    return 0, summary


def main(argv: list[str] | None = None, run_cmd: Callable[..., Any] = subprocess.run) -> int:
    ap = argparse.ArgumentParser(
        description="Public VideoToolbox/IOSurface pixel-transfer probe runner.",
        allow_abbrev=False,
    )
    ap.add_argument("--run", action="store_true", help="Compile and execute the probe (default: plan only).")
    ap.add_argument("--case", choices=CASES, default=None, help="Select one case (default: all five from bgra-copy).")
    args = ap.parse_args(argv)
    rc, summary = execute((args.case,) if args.case else CASES, run_mode=args.run, run_cmd=run_cmd)
    print(json.dumps(summary, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
