#!/usr/bin/env python3
"""Read-only GVA/Metal accelerator diagnostic comparing runtime properties with static Apple kext templates."""
from __future__ import annotations

import argparse
import json
import pathlib
import plistlib
import re
import subprocess
import tempfile
import xml.parsers.expat
from typing import Any, Callable

REPO = pathlib.Path(__file__).resolve().parents[2]
PROBE_SRC = REPO / "subsystems/media/gva_service_probe.m"
PROBE_TIMEOUT_SEC = 15
FRAMEWORKS = ("Foundation", "Metal", "IOKit", "CoreGraphics")
ALLOWED_SERVICES = (
    "NMXAccel",
    "IntelAccelerator",
    "AGXAccelerator",
    "AMDAccelerator",
    "IOAccelerator",
    "other",
)
PROJECT_KEYS = (
    "IOGVAScaler", "IOGVACodec", "IOVARendererID", "IODVDBundleName", "MetalPluginName",
    "IOAccelDisplayPipeCapabilities.DisplayPipeSupported", "IOAccelDisplayPipeCapabilities.TransactionsSupported",
)
APPLE_TEMPLATES: dict[str, pathlib.Path] = {
    "AppleIntelICLGraphics": pathlib.Path("/System/Library/Extensions/AppleIntelICLGraphics.kext/Contents/Info.plist"),
    "AppleIntelKBLGraphics": pathlib.Path("/System/Library/Extensions/AppleIntelKBLGraphics.kext/Contents/Info.plist"),
}
GEN_RE, BUILD_RE = re.compile(r"\AGen[0-9]+\Z"), re.compile(r"\A[A-Za-z0-9]{1,32}\Z")
BUNDLE_RE = re.compile(
    r"\A(?:AppleIntel(?:[A-Z0-9]{2,8})?Graphics(?:VA|MTL)Driver|AppleIntel[A-Z0-9]{2,6}VA|AppleParavirtGPUMetal(?:IOGPUFamily)?"
    r"|AGXMetal[A-Z0-9_]{2,16}|AMD(?:Radeon[A-Z0-9]{0,8}(?:VA|MTL)?|MTL[A-Za-z0-9]{1,12})Driver[0-9]?|XeMTL(?:VA|Graphics(?:VA|MTL))?Driver)(?:\.bundle)?\Z"
)
SCOPE_NOTE = "Read-only diagnostic; static Apple kext templates are NOT real-Mac runtime measurements."


def project(props: Any) -> dict[str, Any]:
    if not isinstance(props, dict):
        return {k: None for k in PROJECT_KEYS}
    out: dict[str, Any] = {}
    for k in ("IOGVAScaler", "IOGVACodec"):
        v = props.get(k)
        if v is None:
            out[k] = None
        elif type(v) is str and GEN_RE.match(v):
            out[k] = v
        else:
            out[k] = "invalid"
    rid = props.get("IOVARendererID")
    if rid is None:
        out["IOVARendererID"] = None
    elif type(rid) is int and 1 <= rid <= 0xFFFFFFFF:
        out["IOVARendererID"] = rid
    else:
        out["IOVARendererID"] = "invalid"
    for k in ("IODVDBundleName", "MetalPluginName"):
        v = props.get(k)
        if v is None:
            out[k] = None
        elif type(v) is not str:
            out[k] = "invalid"
        elif BUNDLE_RE.match(v):
            out[k] = v
        else:
            out[k] = "other"
    caps = props.get("IOAccelDisplayPipeCapabilities")
    for sub in ("DisplayPipeSupported", "TransactionsSupported"):
        key = f"IOAccelDisplayPipeCapabilities.{sub}"
        if caps is None:
            out[key] = None
        elif not isinstance(caps, dict):
            out[key] = "invalid"
        else:
            v = caps.get(sub)
            if v is None:
                out[key] = None
            elif type(v) is bool:
                out[key] = v
            else:
                out[key] = "invalid"
    return out


def classify(runtime_proj: dict[str, Any], template_proj: dict[str, Any]) -> dict[str, list[str]]:
    res: dict[str, list[str]] = {"same": [], "different": [], "missing": []}
    for k in PROJECT_KEYS:
        rv, tv = runtime_proj.get(k), template_proj.get(k)
        if rv is None or tv is None:
            res["missing"].append(k)
        elif (
            rv not in ("invalid", "other")
            and tv not in ("invalid", "other")
            and type(rv) is type(tv)
            and rv == tv
        ):
            res["same"].append(k)
        else:
            res["different"].append(k)
    return res


def load_static_template(path: pathlib.Path) -> dict[str, Any]:
    base: dict[str, Any] = {"source": "static_apple_template", "real_mac_measurement": False}
    try:
        with path.open("rb") as fh:
            data = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError) as exc:
        return {**base, "status": "unavailable", "reason": "template_not_found" if isinstance(exc, FileNotFoundError) else "template_unreadable", "projection": None}
    pers = data.get("IOKitPersonalities") if isinstance(data, dict) else None
    candidates = [
        v for k, v in pers.items()
        if isinstance(k, str) and isinstance(v, dict) and v.get("IOClass") == "IntelAccelerator"
    ] if isinstance(pers, dict) else []
    if not candidates:
        return {**base, "status": "unavailable", "reason": "personality_not_found", "projection": None}
    if len(candidates) > 1:
        return {**base, "status": "unavailable", "reason": "ambiguous_personality", "projection": None}
    return {**base, "status": "available", "projection": project(candidates[0])}


def read_os_build(run_cmd: Callable[..., Any] = subprocess.run) -> str:
    try:
        p = run_cmd(["sw_vers", "-buildVersion"], capture_output=True, text=True, timeout=5, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return "unavailable"
    raw = (p.stdout or "").rstrip("\r\n")
    return raw if p.returncode == 0 and "\n" not in raw and "\r" not in raw and BUILD_RE.match(raw) else "unavailable"


def compile_probe(dst_dir: pathlib.Path, run_cmd: Callable[..., Any] = subprocess.run) -> tuple[pathlib.Path | None, str | None, int | None]:
    if not PROBE_SRC.is_file():
        return None, "missing_probe_source", None
    out = dst_dir / "gva_service_probe"
    cmd = ["xcrun", "clang", "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror",
           *(a for fw in FRAMEWORKS for a in ("-framework", fw)), str(PROBE_SRC), "-o", str(out)]
    try:
        p = run_cmd(cmd, capture_output=True, text=True, timeout=60, check=False)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, ("compile_timeout" if isinstance(exc, subprocess.TimeoutExpired) else "compile_exec_error"), None
    return (out, None, 0) if p.returncode == 0 else (None, "compile_failed", p.returncode)


def _parse_probe(stdout: str) -> dict[str, Any] | None:
    raw = stdout.rstrip("\r\n")
    try:
        data = json.loads(raw) if raw and "\n" not in raw and "\r" not in raw else None
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    svc, cnt, match, props = data.get("service"), data.get("accelerator_count"), data.get("accelerator_match"), data.get("properties")
    main_match = data.get("main_display_match")
    if (
        type(svc) is not str
        or svc not in ALLOWED_SERVICES
        or type(cnt) is not int
        or cnt < 0
        or type(match) is not bool
        or (main_match is not None and type(main_match) is not bool)
        or type(props) is not dict
    ):
        return None
    return {
        "service": svc,
        "accelerator_count": cnt,
        "accelerator_match": match,
        "main_display_match": main_match,
        "projection": project(props),
    }


def execute(run_mode: bool, run_cmd: Callable[..., Any] = subprocess.run, templates: dict[str, pathlib.Path] | None = None) -> tuple[int, dict[str, Any]]:
    tpl_map = APPLE_TEMPLATES if templates is None else templates
    summary: dict[str, Any] = {
        "mode": "run" if run_mode else "plan", "ok": True, "executed": False, "host_provenance": "unverified",
        "note": SCOPE_NOTE, "timeout_sec": PROBE_TIMEOUT_SEC, "keys": list(PROJECT_KEYS),
        "static_templates": list(tpl_map), "runtime": None, "templates": {}, "comparison": {},
    }
    def fail(reason: str, **extra: Any) -> tuple[int, dict[str, Any]]:
        summary.update(ok=False, reason=reason, **extra)
        return 1, summary
    if not run_mode:
        return 0, summary
    with tempfile.TemporaryDirectory(prefix="flmh-gva-") as td:
        bin_path, cerr, crc = compile_probe(pathlib.Path(td), run_cmd=run_cmd)
        if cerr or bin_path is None:
            return fail(cerr or "compile_failed", compile_rc=crc)
        summary["executed"] = True
        try:
            p, exc_reason = run_cmd([str(bin_path), "--collect"], capture_output=True, text=True, timeout=PROBE_TIMEOUT_SEC, check=False), None
        except (subprocess.TimeoutExpired, OSError) as exc:
            p, exc_reason = None, ("probe_timeout" if isinstance(exc, subprocess.TimeoutExpired) else "probe_exec_error")
    summary["templates"] = {name: load_static_template(path) for name, path in tpl_map.items()}
    rt: dict[str, Any] = {"source": "runtime_device", "os_build": read_os_build(run_cmd)}
    if p is None:
        return fail(exc_reason or "probe_exec_error", runtime=rt)
    rt.update({"returncode": p.returncode, **({"signal": -p.returncode} if p.returncode < 0 else {})})
    parsed = _parse_probe(p.stdout or "") if p.returncode == 0 else None
    if p.returncode != 0 or parsed is None:
        return fail("probe_signal" if p.returncode < 0 else "probe_nonzero_exit" if p.returncode != 0 else "invalid_probe_output", runtime=rt)
    rt.update(parsed)
    summary["runtime"] = rt
    if parsed["accelerator_count"] < 1 or parsed["accelerator_match"] is not True:
        return fail("no_accelerator_found" if parsed["accelerator_count"] < 1 else "accelerator_not_matched")
    summary["comparison"] = {
        name: ({"status": "compared", **classify(parsed["projection"], tpl["projection"])} if tpl["status"] == "available" else {"status": "unavailable"})
        for name, tpl in summary["templates"].items()
    }
    summary["reason"] = "ok"
    return 0, summary


def main(argv: list[str] | None = None, run_cmd: Callable[..., Any] = subprocess.run) -> int:
    ap = argparse.ArgumentParser(description="Read-only GVA/Metal accelerator service diagnostic.", allow_abbrev=False)
    ap.add_argument("--run", action="store_true", help="Compile and execute the probe (default: plan only).")
    rc, summary = execute(run_mode=ap.parse_args(argv).run, run_cmd=run_cmd)
    print(json.dumps(summary, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
