#!/usr/bin/env python3
"""Read-only native macOS parity suite for FLMH-XX-PCB.

Runs self-contained automated probes (Metal/MPS/Vision contract, CoreAudio
real-time 0-xrun, display/120Hz Hitch Time Ratio, pmset sleep/DarkWake audit,
Wi-Fi/NVMe smoke, optional VideoToolbox 5-codec & Genie bench) and prints the
companion external industry conformance checklist (WebGPU/WebGL CTS, BrowserBench,
TestUFO, Geekbench AI, GFXBench Metal, FairPlay DRM, WTLHackintoshTest).

Uses temporary fixtures and normal user caches. Never modifies EFI, NVRAM,
/Library, /System, or power policy.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from frame_timeline import parse_tl_lines, summarize_rows  # noqa: E402

CACHE_DIR = Path.home() / "Library" / "Caches" / "flmh-native-parity"

# Apple WWDC20 10077 & real-Mac reference thresholds.
LID_WAKE_TARGET_S = 2.0
SLEEP_DRAIN_TARGET_PCT_PER_H = 1.0
NVME_SMOKE_MIN_MB_S = 300.0

EXTERNAL_SUITES: tuple[tuple[str, str, str], ...] = (
    ("WebGPU CTS", "Metal backend spec conformance (280k+ tests; run by subtree)",
     "https://gpuweb.github.io/cts/standalone/"),
    ("Khronos WebGL 2.0 CTS", "Safari WebGL-Metal & Chrome ANGLE-Metal conformance",
     "https://registry.khronos.org/webgl/sdk/tests/webgl-conformance-tests.html"),
    ("BrowserBench (MotionMark / Speedometer)", "Apple WebKit compositor & interactive UX",
     "https://browserbench.org/"),
    ("TestUFO Timing & Frame Skipping", "120Hz VSync jitter graph & physical frame-skip check",
     "https://testufo.com/animation-time-graph/  |  https://testufo.com/frameskipping"),
    ("Geekbench 7 / Geekbench AI", "CPU, Metal & CoreML/MPS scores vs real Mac baselines",
     "https://www.geekbench.com/  |  https://www.geekbench.com/ai/"),
    ("GFXBench Metal", "Sustained 3D render quality & thermal stability",
     "https://gfxbench.com/"),
    ("FairPlay DRM (Safari)", "Apple TV+ free premiere / Netflix / Prime HDCP boundary check",
     "https://dortania.github.io/OpenCore-Post-Install/universal/drm.html"),
    ("WTLHackintoshTest (119 probes)", "Full macOS-on-PC hardware/service feature probe",
     "python3 ../upstream/WTLHackintoshTest/ft.py"),
)


def parse_pmset_settings(text: str) -> dict[str, int | str]:
    """Parse `pmset -g` key-value settings."""
    out: dict[str, int | str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z][A-Za-z0-9_]*)\s+([^\s(]+)", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if re.fullmatch(r"-?\d+", val):
            out[key] = int(val)
        else:
            out[key] = val
    return out


def parse_pmset_assertions(text: str) -> dict[str, Any]:
    """Parse `pmset -g assertions` counts and active sleep-preventing owners."""
    counts: dict[str, int] = {}
    owners: list[dict[str, str]] = []
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z][A-Za-z0-9_]+)\s+(\d+)\s*$", line)
        if m:
            counts[m.group(1)] = int(m.group(2))
            continue
        om = re.match(r'^\s*pid\s+\d+\(([^)]+)\):\s+\[[^\]]+\]\s+\S+\s+([A-Za-z0-9_]+)\s+named:\s+"([^"]*)"', line)
        if om:
            # Assertion descriptions can include device names and document paths.
            owners.append({"process": om.group(1), "kind": om.group(2)})
    sleep_blockers = [
        o for o in owners
        if o["kind"] in ("PreventUserIdleSystemSleep", "PreventSystemSleep", "NoIdleSleepAssertion")
    ]
    return {"counts": counts, "sleep_blockers": sleep_blockers}


_PM_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_CHARGE_RE = re.compile(r"Charge:(\d+)%")
_WAKETIME_RE = re.compile(r"WakeTime:\s*([0-9.]+)\s*sec")


def _parse_ts(line: str) -> datetime | None:
    m = _PM_TS_RE.match(line.strip())
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_pmset_log(text: str) -> dict[str, Any]:
    """Extract sleep sessions, DarkWake counts, Lid WakeTime, and battery drain %/h."""
    sleeps = 0
    wakes = 0
    dark_wakes = 0
    wake_times_s: list[float] = []
    drain_sessions: list[dict[str, Any]] = []
    dark_reasons: dict[str, int] = {}

    sleep_start_ts: datetime | None = None
    sleep_start_pct: int | None = None
    sleep_on_batt = False

    for line in text.splitlines():
        ts = _parse_ts(line)
        if "using ac" in line.lower():
            sleep_on_batt = False
        if "\tSleep " in line or " Sleep  " in line or "Entering Sleep state" in line:
            if "Entering Sleep state" in line:
                sleeps += 1
                sleep_start_ts = ts
                cm = _CHARGE_RE.search(line)
                sleep_start_pct = int(cm.group(1)) if cm else None
                sleep_on_batt = "using batt" in line.lower()
        elif "DarkWake from" in line:
            dark_wakes += 1
            rm = re.search(r"due to\s+([^:]+?)(?:/|:|\s+Using)", line)
            reason = rm.group(1).strip() if rm else "unknown"
            dark_reasons[reason] = dark_reasons.get(reason, 0) + 1
        elif "Wake from" in line and "DarkWake" not in line:
            wakes += 1
            wm = _WAKETIME_RE.search(line)
            if wm:
                wake_times_s.append(float(wm.group(1)))
            cm = _CHARGE_RE.search(line)
            if (sleep_start_ts and ts and sleep_start_pct is not None and cm and
                    sleep_on_batt and "using batt" in line.lower()):
                hours = (ts - sleep_start_ts).total_seconds() / 3600.0
                end_pct = int(cm.group(1))
                if hours >= 0.5 and sleep_start_pct >= end_pct:
                    drain_sessions.append({
                        "hours": round(hours, 2),
                        "drop_pct": sleep_start_pct - end_pct,
                        "pct_per_hour": round((sleep_start_pct - end_pct) / hours, 2),
                    })
            sleep_start_ts = None
            sleep_start_pct = None
            sleep_on_batt = False
        elif "WakeTime:" in line:
            wm = _WAKETIME_RE.search(line)
            if wm:
                wake_times_s.append(float(wm.group(1)))

    max_wake = round(max(wake_times_s), 3) if wake_times_s else None
    max_drain = max((s["pct_per_hour"] for s in drain_sessions), default=None)
    return {
        "sleep_entries": sleeps,
        "full_wakes": wakes,
        "dark_wakes": dark_wakes,
        "dark_wake_reasons": dark_reasons,
        "wake_times_s": wake_times_s,
        "max_wake_time_s": max_wake,
        "battery_sleep_sessions": drain_sessions,
        "max_drain_pct_per_h": max_drain,
    }


_CW_PHY = {1: "802.11a", 2: "802.11b", 3: "802.11g", 4: "802.11n", 5: "802.11ac", 6: "802.11ax", 7: "802.11be"}
_CW_WIDTH = {1: 20, 2: 40, 3: 80, 4: 160}
_CW_BAND = {1: "2.4GHz", 2: "5GHz", 3: "6GHz"}


def parse_wifi_link(text: str) -> dict[str, Any]:
    """Parse sanitized Wi-Fi PHY/channel-width/rate from CoreWLAN or SPAirPortDataType."""
    if text.strip().startswith("corewlan "):
        kv = dict(tok.split("=", 1) for tok in text.strip().split()[1:] if "=" in tok)
        phy_code = int(kv.get("phy", "0") or 0)
        width_code = int(kv.get("width", "0") or 0)
        band_code = int(kv.get("band", "0") or 0)
        tx = int(kv.get("tx", "0") or 0)
        return {
            "status": "Connected" if kv.get("power") == "true" and tx > 0 else "Disconnected",
            "phy_mode": _CW_PHY.get(phy_code, "unknown"),
            "band": _CW_BAND.get(band_code, "unknown"),
            "channel_width_mhz": _CW_WIDTH.get(width_code),
            "tx_rate_mbps": tx or None,
        }
    phy = re.search(r"PHY Mode:\s*([^\n]+)", text)
    chan = re.search(r"Channel:\s*(\d+)\s*\(([^)]+)\)", text)
    rate = re.search(r"Transmit Rate:\s*(\d+)", text)
    status = re.search(r"Status:\s*([^\n]+)", text)
    width_mhz = None
    band = None
    if chan:
        wm = re.search(r"(\d+)\s*MHz", chan.group(2))
        if wm:
            width_mhz = int(wm.group(1))
        bm = re.search(r"([256](?:\.4)?\s*GHz)", chan.group(2))
        if bm:
            band = bm.group(1).replace(" ", "")
    return {
        "status": status.group(1).strip() if status else "unknown",
        "phy_mode": phy.group(1).strip() if phy else "unknown",
        "band": band or "unknown",
        "channel_width_mhz": width_mhz,
        "tx_rate_mbps": int(rate.group(1)) if rate else None,
    }


def parse_nvmtl_stage(text: str) -> dict[str, Any]:
    """Parse policy stage and deny count from nvmtl-allow.txt."""
    stage = "unknown"
    denies = 0
    allows = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            m = re.match(r"^#\s*policy-stage:\s*([A-Za-z0-9_-]+)", line)
            if m:
                stage = m.group(1)
            continue
        if line.startswith("-"):
            denies += 1
        else:
            allows += 1
    return {"stage": stage, "denies": denies, "allows": allows}


def _run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd, cwd=REPO, capture_output=True, text=True, errors="replace", timeout=timeout,
            env=dict(os.environ, LC_ALL="C"),
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timeout after {timeout}s")


def _probe_arch(override: str | None = None) -> str:
    raw = (override or os.environ.get("FLMH_PROBE_ARCH") or platform.machine() or "x86_64").strip()
    return "arm64" if raw in ("arm64", "aarch64") else "x86_64"


def _ensure_probe(name: str, frameworks: tuple[str, ...], arch: str | None = None) -> Path:
    src = REPO / "tests" / f"{name}.m"
    target_arch = _probe_arch(arch)
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:12]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CACHE_DIR, 0o700)
    binary = CACHE_DIR / f"{name}-{target_arch}-{digest}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    cmd = ["xcrun", "clang", "-arch", target_arch, "-O2", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
           str(src)]
    for fw in frameworks:
        cmd.extend(["-framework", fw])
    cmd.extend(["-framework", "Foundation", "-o", str(binary)])
    cp = _run(cmd, timeout=60)
    if cp.returncode != 0:
        raise RuntimeError(f"failed to build {name}: {cp.stderr.strip()}")
    return binary


def check_identity_trust() -> dict[str, Any]:
    cp = _run([sys.executable, str(SCRIPT_DIR / "run_identity.py"), "--json"], timeout=20)
    allow_live = Path("/Library/GPUBundles/nvmtl-allow.txt")
    allow_repo = REPO / "subsystems/security/nvmtl-allow.txt"
    allow_info = parse_nvmtl_stage((allow_live if allow_live.is_file() else allow_repo).read_text())
    if cp.returncode != 0 or not cp.stdout.strip():
        return {"id": "identity_trust", "status": "FAIL", "summary": "run_identity failed", "data": allow_info}
    ident = json.loads(cp.stdout)
    mismatches = ident.get("mismatches") or []
    sec = ident.get("security") or {}
    sealed = sec.get("snapshot_sealed")
    ws = ident.get("window_server") or {}
    ws_drift = ws.get("start_before_disk")
    ok = (not mismatches) and (sealed == "Yes") and (ws_drift is not True)
    mapped = ws.get("mapped_node")
    verified = (mapped not in (None, "unknown") and mapped == (ident.get("xemtl_disk") or {}).get("node")
                and ws_drift is False and allow_live.is_file()
                and sec.get("amfi_loaded") is True and sec.get("nmtrust_loaded") is True)
    summary = (f"mismatches={len(mismatches)} ssv_sealed={sealed} "
               f"amfi={sec.get('amfi_loaded')} nmtrust={sec.get('nmtrust_loaded')} "
               f"allow_stage={allow_info['stage']} denies={allow_info['denies']} "
               f"policy_source={'live' if allow_live.is_file() else 'repo'} "
               f"ws_node={'unknown' if mapped in (None, 'unknown') else 'observed'}")
    if mismatches:
        summary += f" ({'; '.join(mismatches)})"
    return {
        "id": "identity_trust",
        "status": ("PASS" if verified else "WARN") if ok else "FAIL",
        "summary": summary,
        "data": {"mismatches": mismatches, "security": sec, "allow": allow_info},
    }


def check_metal_mps_vision(skip_vision: bool = False) -> dict[str, Any]:
    frameworks = ("IOKit", "Metal", "MetalPerformanceShaders", "Vision",
                  "CoreML", "CoreGraphics", "CoreText")
    binary = _ensure_probe("metal_native_contract", frameworks)
    cmd = [str(binary), "--json"]
    if skip_vision:
        cmd.append("--skip-vision")
    cp = _run(cmd, timeout=90)
    if not cp.stdout.strip():
        return {"id": "metal_mps_vision", "status": "FAIL",
                "summary": cp.stderr.strip() or f"rc={cp.returncode}", "data": {}}
    data = json.loads(cp.stdout)
    ok = bool(data.get("ok")) and cp.returncode == 0
    failed_names = [c["name"] for c in data.get("checks", []) if not c.get("ok")]
    summary = f"{data.get('passed', 0)}/{data.get('total', 0)} passed on {data.get('device', 'unknown')}"
    if failed_names:
        summary += f" (failed: {', '.join(failed_names)})"
    return {"id": "metal_mps_vision", "status": "PASS" if ok else "FAIL", "summary": summary, "data": data}


def check_coreaudio_rt(seconds: float = 3.0) -> dict[str, Any]:
    binary = _ensure_probe("coreaudio_realtime_probe", ("AudioToolbox", "CoreAudio"))
    cp = _run([str(binary), "--json", "--seconds", f"{seconds:.1f}"], timeout=int(seconds) + 20)
    if not cp.stdout.strip():
        return {"id": "coreaudio_rt", "status": "FAIL",
                "summary": cp.stderr.strip() or f"rc={cp.returncode}", "data": {}}
    data = json.loads(cp.stdout)
    ok = bool(data.get("ok")) and cp.returncode == 0
    summary = (f"{data.get('transport', '?')} {int(data.get('sample_rate_hz', 0))}Hz/"
               f"{data.get('buffer_frames', 0)}f "
               f"xruns={data.get('overload_xruns', '?')} late={data.get('late_callbacks', '?')} "
               f"p99={data.get('interval_p99_ms', '?')}ms max={data.get('interval_max_ms', '?')}ms")
    return {"id": "coreaudio_rt", "status": "PASS" if ok else "FAIL", "summary": summary, "data": data}


def check_display_smoothness(with_bench: bool = False) -> dict[str, Any]:
    tl_cp = _run(["sysctl", "-n", "debug.nvaccel_iop_xe_tl"], timeout=5)
    irq_cp = _run(["sysctl", "-n", "debug.xegfx_irq_max_us"], timeout=5)
    disp_cp = _run(["bash", str(SCRIPT_DIR / "smooth.sh"), "display"], timeout=20)
    mode_line = next((ln.strip() for ln in disp_cp.stdout.splitlines() if ln.startswith("current ")), "unknown")
    hz_m = re.search(r"@(\d+)", mode_line)
    hz = float(hz_m.group(1)) if hz_m else None
    irq_us = int(irq_cp.stdout.strip()) if irq_cp.stdout.strip().isdigit() else None

    _, rows = parse_tl_lines(tl_cp.stdout.splitlines())
    stats = summarize_rows(rows)
    bench_out = None
    bench_ok = True
    steady_hitch = None
    if with_bench:
        bcp = _run(["bash", str(SCRIPT_DIR / "smooth.sh"), "bench", "4"], timeout=90)
        bench_ok = bcp.returncode == 0
        bench_out = [ln for ln in bcp.stdout.splitlines() if ln.startswith(("steady ", "genie ", "  driver "))]
        for ln in bench_out:
            if ln.startswith("  driver steady "):
                hm = re.search(r"(hitch_proxy_ms_per_s=\S+\s+hitch_grade=\S+)", ln)
                if hm:
                    steady_hitch = hm.group(1)
                    break

    ok = (tl_cp.returncode == 0 and bool(rows) and bench_ok and not stats["failed_rows"]
          and (irq_us is None or irq_us < 5000))
    segments = "\n".join(bench_out or [])
    grades = re.findall(r"\bhitch_grade=(\S+)", segments)
    if re.search(r"\b(?:failed_rows=[1-9]\d*|settled=0)\b", segments):
        ok = False
    incomplete = (not hz or irq_us is None or disp_cp.returncode != 0 or
                  (with_bench and (not steady_hitch or len(grades) != 7 or any(g != "good" for g in grades))))
    summary = (f"{mode_line}; irq_max={irq_us}us; "
               f"live_tl_mark_p95={stats['mark_p95_us']}us idle_frame_gap_p95={stats['latch_p95_us']}us "
               f"failed={stats['failed_rows']}")
    if steady_hitch:
        summary += f"; steady {steady_hitch}; good segments={grades.count('good')}/7"
    else:
        summary += " (no steady hitch measurement)" if with_bench else " (live counters only)"
    return {
        "id": "display_smoothness",
        "status": ("WARN" if incomplete else "PASS") if ok else "FAIL",
        "summary": summary,
        "data": {
            "display_mode": mode_line,
            "panel_hz": hz,
            "xegfx_irq_max_us": irq_us,
            "timeline": stats,
            "steady_hitch": steady_hitch,
            "bench_lines": bench_out,
        },
    }


def check_videotoolbox_hw(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {"id": "videotoolbox_hw", "status": "SKIP",
                "summary": "run with --with-vt or --full (5-codec HW decode: h264/hevc/main10/av1/vp9)",
                "data": {}}
    cp = _run([sys.executable, str(REPO / "subsystems/media/verify_vt_cold.py"), "cold", "metal"], timeout=240)
    rows = re.findall(r"^(cold|metal) ([0-5])/5 hardware sessions$", cp.stdout, re.MULTILINE)
    counts = {group: int(n) for group, n in rows}
    # The cold observer permits only -12906 in addition to success. Never
    # promote that known limitation to a clean pass via the warmed result.
    if cp.returncode != 0 or len(rows) != 2 or "cold" not in counts or counts.get("metal") != 5:
        status = "FAIL"
    else:
        status = "PASS" if counts["cold"] == 5 else "WARN"
    return {"id": "videotoolbox_hw", "status": status,
            "summary": f"cold {counts.get('cold', '?')}/5, Metal first {counts.get('metal', '?')}/5 (rc={cp.returncode})",
            "data": {"sessions": counts, "returncode": cp.returncode}}


def check_vt_transfer(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {"id": "vt_pixel_transfer", "status": "SKIP",
                "summary": "run with --with-vt or --full (8/10-bit to BGRA)", "data": {}}
    probe = _ensure_probe("vt_pixel_transfer", ("VideoToolbox", "CoreVideo", "Metal"))
    cp = _run([str(probe)], timeout=120)
    rows = re.findall(r"^(x420|420v|xf20|420f) BGRA PASS ([0-9]+\.[0-9]+) ms$", cp.stdout, re.MULTILINE)
    times = {fmt: float(ms) for fmt, ms in rows}
    ok = cp.returncode == 0 and len(rows) == len(times) == 4
    return {"id": "vt_pixel_transfer", "status": "PASS" if ok else "FAIL",
            "summary": f"1080p BGRA {len(times)}/4 pixel checks (rc={cp.returncode})",
            "data": {"transfer_and_verify_ms": times}}


def check_power_sleep_audit() -> dict[str, Any]:
    g = parse_pmset_settings(_run(["pmset", "-g"], timeout=10).stdout)
    a = parse_pmset_assertions(_run(["pmset", "-g", "assertions"], timeout=10).stdout)
    log = parse_pmset_log(_run(["pmset", "-g", "log"], timeout=15).stdout)
    batt_txt = _run(["pmset", "-g", "batt"], timeout=10).stdout
    charge = re.search(r"InternalBattery[^\n]*?\b(\d{1,3})%", batt_txt)
    batt_line = charge.group(1) + "%" if charge else "unknown"

    wake_bad = log["max_wake_time_s"] is not None and log["max_wake_time_s"] > LID_WAKE_TARGET_S
    drain_bad = (log["max_drain_pct_per_h"] is not None
                 and log["max_drain_pct_per_h"] > SLEEP_DRAIN_TARGET_PCT_PER_H)
    missing = g.get("SleepDisabled") != 0 or log["max_wake_time_s"] is None or not log["battery_sleep_sessions"]
    status = "WARN" if (wake_bad or drain_bad or missing) else "PASS"
    summary = (f"SleepDisabled={g.get('SleepDisabled', '?')} blockers={len(a['sleep_blockers'])} "
               f"sleeps={log['sleep_entries']} darkwakes={log['dark_wakes']} "
               f"max_wake={log['max_wake_time_s']}s")
    if log["max_drain_pct_per_h"] is not None:
        summary += f" max_drain={log['max_drain_pct_per_h']}%/h"
    return {
        "id": "power_sleep_audit",
        "status": status,
        "summary": summary,
        "data": {"settings": g, "assertions": a, "log": log, "battery": batt_line},
    }


def check_wifi_storage_smoke() -> dict[str, Any]:
    cw_snippet = (
        "import CoreWLAN; "
        "if let i = CWWiFiClient.shared().interface() { "
        "let c = i.wlanChannel(); "
        "print(\"corewlan power=\\(i.powerOn()) phy=\\(i.activePHYMode().rawValue) "
        "tx=\\(Int(i.transmitRate())) width=\\(c?.channelWidth.rawValue ?? 0) "
        "band=\\(c?.channelBand.rawValue ?? 0)\") }"
    )
    wifi_cp = _run(["swift", "-e", cw_snippet], timeout=10)
    wifi = parse_wifi_link(wifi_cp.stdout)
    # 64 MiB sequential write + fsync + read smoke in a temporary directory.
    size_mb = 64
    block = os.urandom(1024 * 1024)
    with tempfile.TemporaryDirectory(prefix="flmh-nvme-smoke-") as tmp:
        f = Path(tmp) / "smoke.bin"
        t0 = time.perf_counter()
        with open(f, "wb") as fh:
            for _ in range(size_mb):
                fh.write(block)
            fh.flush()
            os.fsync(fh.fileno())
        write_mb_s = size_mb / max(1e-6, time.perf_counter() - t0)
        t1 = time.perf_counter()
        total = 0
        with open(f, "rb") as fh:
            while chunk := fh.read(1024 * 1024):
                total += len(chunk)
        read_mb_s = size_mb / max(1e-6, time.perf_counter() - t1)

    ok = total == size_mb * 1024 * 1024 and write_mb_s >= NVME_SMOKE_MIN_MB_S
    summary = (f"Wi-Fi {wifi['status']} {wifi['phy_mode']} {wifi['band']} {wifi['channel_width_mhz'] or '?'}MHz "
               f"tx={wifi['tx_rate_mbps'] or '?'}Mbps; "
               f"temporary file write={write_mb_s:.0f}MiB/s buffered read={read_mb_s:.0f}MiB/s")
    return {
        "id": "wifi_storage_smoke",
        "status": ("PASS" if wifi["status"] == "Connected" else "WARN") if ok else "FAIL",
        "summary": summary,
        "data": {"wifi": wifi, "nvme_write_mb_s": round(write_mb_s, 1),
                 "nvme_read_mb_s": round(read_mb_s, 1)},
    }


def render_report(results: list[dict[str, Any]], show_external: bool = True) -> str:
    lines = ["=== Native macOS Parity Suite (FLMH-XX-PCB) ===", ""]
    lines.append("| Check | Status | Summary |")
    lines.append("| --- | --- | --- |")
    for r in results:
        lines.append(f"| `{r['id']}` | **{r['status']}** | {r['summary']} |")
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    skipped = sum(1 for r in results if r["status"] == "SKIP")
    warned = sum(1 for r in results if r["status"] == "WARN")
    lines.append("")
    lines.append(f"Totals: PASS={passed} WARN={warned} SKIP={skipped} FAIL={failed}")
    if show_external:
        lines.append("")
        lines.append("=== Companion External Industry Conformance & UX Suites ===")
        for name, scope, target in EXTERNAL_SUITES:
            lines.append(f"- {name}: {scope}\n    {target}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="include 5-codec VideoToolbox + Genie bench")
    parser.add_argument("--with-vt", action="store_true", help="test cold and Metal-first decode, prepare and verify BGRA transfers")
    parser.add_argument("--with-bench", action="store_true", help="run smooth.sh bench continuous animation")
    parser.add_argument("--skip-vision", action="store_true", help="skip Vision OCR inside Metal probe")
    parser.add_argument("--audio-seconds", type=float, default=3.0, help="CoreAudio probe duration (default 3s)")
    parser.add_argument("--arch", choices=("x86_64", "arm64"), help="override probe clang architecture (default: host arch)")
    parser.add_argument("--json", dest="json_path", type=Path, help="write sanitized JSON report to path")
    parser.add_argument("--no-external", action="store_true", help="omit companion external checklist")
    args = parser.parse_args(argv)
    if args.arch:
        os.environ["FLMH_PROBE_ARCH"] = args.arch

    results = [
        check_identity_trust(),
        check_metal_mps_vision(skip_vision=args.skip_vision),
        check_coreaudio_rt(seconds=args.audio_seconds),
        check_display_smoothness(with_bench=args.full or args.with_bench),
        check_videotoolbox_hw(enabled=args.full or args.with_vt),
        check_vt_transfer(enabled=args.full or args.with_vt),
        check_power_sleep_audit(),
        check_wifi_storage_smoke(),
    ]
    print(render_report(results, show_external=not args.no_external))
    if args.json_path:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(json.dumps({"checks": results}, indent=2) + "\n", encoding="utf-8")
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
