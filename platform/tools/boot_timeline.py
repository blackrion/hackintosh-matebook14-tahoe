#!/usr/bin/env python3
"""Reconstruct one boot in compact log emission order. Never sort by wall time.

When present, summarize login signals and WindowServer delays from the first
desktop frame through the end of the capture. TTI and TBT are log-based proxies.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
import json
import re
import subprocess
from typing import Iterable

NS = 1_000_000_000
LINE = re.compile(
    r"^\s*(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+(?:[+-]\d{4})?)\s+\S+\s+"
    r"(\w+)\[\d+(?::[^\]]+)?\]:?\s*(.*)$"
)
ANCHOR = re.compile(r"\[PCIe:0\s+(\d{1,20})\s+ns\]|\[System Event\]\s*\[(\d{1,20})\]")
TIME_ADJUST = re.compile(r"\bcmd,apply,src,settimeofday,.*?\badjust,([+-]?\d+(?:\.\d+)?),success,1\b")
READY = {
    "desktop_ready": ("Dock", "Posting com.apple.desktop.ready"),
    "login_complete": ("loginwindow", "LoginComplete"),
    "session_ready": ("loginwindow", "Posting session ready"),
    "controlcenter_ready": ("ControlCenter", "SignalReady"),
}
WS_TIMEOUTS = {
    "ca_fence_timeouts": "timed out fence",
    "ca_sync_timeouts": "synchronize timed out",
    "ws_ping_timeouts": "failed to act on a ping it dequeued before timing out",
}
RENDER_DELAY = re.compile(r"Render::Server callback delayed by (\d+(?:\.\d+)?)s\b")
# Only read existing SkyLight connection records. Never invoke a sampling tool.
CONNECTION_KEY = "spindump_conns"
CONNECTION_CLIENT = CONNECTION_KEY.removesuffix("_conns")
PMAP = re.compile(r"\bpmap_startup\b")
PUBLISH = re.compile(r"\bchild (XHCI|TXHC)\(")
DRIVER_START = re.compile(
    r"(?P<driver>[A-Za-z0-9_.:-]+)(?:\[0x[0-9a-fA-F]+\])?::start took (?P<ms>\d+) ms\b"
)
KMS_COMMIT = re.compile(r"kms: commit .*?-> 0 in (\d+) us\b")
KMS_COMMITTED = re.compile(
    r"kms: committed .*?ok: (fastset|modeset|unchanged) initial_fastset [01]\b.*?\bpsr ([01])\b"
)
KMS_ATOMIC = re.compile(r"kms: atomic .*?\bin (\d+) us\b")
STALL_US = 50_000
SWITCH = re.compile(
    r"iop: atomic plane now\s+(?:\d+x\d+\s+)?(\S+).*?\((\d+) us,\s*switch (\d+)\)"
)
MILESTONES = {
    "pmap_startup": PMAP,
    "nvme_ready": re.compile(r"Successfully initialized NVMe drive"),
    "multitouch_ready": re.compile(r"AppleMultitouchDevice::start.*Successfully started"),
    "const_data_ro": re.compile(r"Marking const DATA read-only"),
    "got_boot_device": re.compile(r"Got boot device\s*="),
    "xegfx_claim": re.compile(r"child XeGfxFBClaim|claim start:"),
    "xegfx_nub": re.compile(r"child XeGfxDisplayNub|claiming XeGfxDisplayNub"),
    "boot_fb_preserved": re.compile(r"present: first adapter frame.*\(boot-fb preserved\)"),
    "accel_boot_armed_ready": re.compile(r"boot-armed: READY in (\d+(?:\.\d+)?) ms"),
    "ws_fb_open": re.compile(r"M3d: open\(\) RELEASED"),
    "first_atomic_desktop_frame": re.compile(r"iop: atomic plane resize\+layout ->.*\((\d+) us\)"),
}


@dataclass(frozen=True)
class Entry:
    wall_ns: int
    process: str
    message: str
    line: str
    anchor_ns: int | None
    adjust_ns: int | None = None
    ready: str | None = None

    @property
    def kernel(self) -> bool:
        return self.process == "kernel"


def parse_log(lines: Iterable[str]) -> list[Entry]:
    """Keep all intervening kernel messages, including unrecognized ones."""
    entries = []
    for line in lines:
        match = LINE.match(line)
        if not match:
            continue
        stamp, process, message = match.groups()
        ready = adjust_ns = None
        if process == "timed":
            adjustment = TIME_ADJUST.search(message)
            if not adjustment:
                continue
            adjust_ns = int(Decimal(adjustment[1]) * NS)
        elif process == CONNECTION_CLIENT:
            if "SkyLight" not in message or "New connection" not in message:
                continue
        elif process not in ("kernel", "NMXAccel", "WindowServer"):
            ready = next((name for name, (source, marker) in READY.items()
                          if process == source and marker in message), None)
            if not ready:
                continue
        try:
            wall = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        # Integer arithmetic avoids rounding a threshold crossing at epoch scale.
        elapsed = wall.replace(tzinfo=None) - datetime.min - (wall.utcoffset() or timedelta())
        wall_ns = elapsed // timedelta(microseconds=1) * 1000
        anchor = ANCHOR.search(message) if process == "kernel" else None
        ns = int(anchor[1] or anchor[2]) if anchor else None
        entries.append(Entry(wall_ns, process, message, line.rstrip(), ns, adjust_ns, ready))
    return entries


def correct_clock_steps(entries: list[Entry]) -> tuple[list[Entry], list[int]]:
    """Remove measured wall-clock steps before fitting uptime. Keep raw lines intact."""
    steps = {}
    rtc = None
    for i, entry in enumerate(entries):
        if entry.kernel and "setGMTTimeOfDay" in entry.message:
            rtc = i
        elif entry.adjust_ns is not None:
            # AppleRTC logs just before the change, timed confirms it afterwards.
            if abs(entry.adjust_ns) > 2 * NS:
                steps[rtc + 1 if rtc is not None else i] = entry.adjust_ns
            rtc = None

    # Compare wall minus uptime, never the length of a quiet boot interval.
    # Prefer an explicit adjustment over estimating the same step again.
    anchors = [i for i, e in enumerate(entries) if e.anchor_ns is not None]
    for a, b in zip(anchors, anchors[1:]):
        if any(a < k <= b for k in steps):
            continue
        before, after = entries[a], entries[b]
        delta = (after.wall_ns - before.wall_ns) - (after.anchor_ns - before.anchor_ns)
        if abs(delta) > 2 * NS:
            # Sparse anchors give the magnitude but only bracket the boundary.
            # Use the largest gap in the observed direction within that bracket.
            boundary = (max if delta > 0 else min)(
                range(a + 1, b + 1),
                key=lambda j: entries[j].wall_ns - entries[j - 1].wall_ns,
            )
            steps[boundary] = delta

    if not steps:
        return entries, []
    corrected = []
    total = 0
    for i, entry in enumerate(entries):
        total += steps.get(i, 0)
        corrected.append(replace(entry, wall_ns=entry.wall_ns - total) if total else entry)
    return corrected, [steps[i] for i in sorted(steps)]


def synchronize(entries: list[Entry]) -> tuple[list[int], list[int], int]:
    """Split at any remaining kernel rollbacks, then fit a wall-to-uptime offset per segment.

    An anchor can date earlier records in its segment as well as later ones.
    Without a new anchor the elapsed time across a step is unknowable. Join
    the two adjacent kernel records at the same uptime (a lower bound).
    """
    starts = [0]
    steps = []
    previous = None
    for i, entry in enumerate(entries):
        if entry.kernel:
            if previous is not None and previous - entry.wall_ns > 2 * NS:
                steps.append(previous - entry.wall_ns)
                starts.append(i)
            previous = entry.wall_ns

    times = []
    unanchored_steps = 0
    for start, end in zip(starts, starts[1:] + [len(entries)]):
        segment = entries[start:end]
        if not segment:
            continue
        last = times[-1] if times else 0
        anchors = (e for e in segment if e.anchor_ns is not None)
        upcoming = next(anchors, None)
        if upcoming is not None and not PMAP.search(segment[0].message):
            offset = upcoming.anchor_ns - upcoming.wall_ns
        else:
            offset = last - segment[0].wall_ns
            if start:
                unanchored_steps += 1

        # A coarse wall timestamp must never push a later precise anchor
        # forward. Bound each intervening estimate by its next anchor.
        for entry in segment:
            if entry.anchor_ns is not None:
                offset = entry.anchor_ns - entry.wall_ns
                upcoming = next(anchors, None)
            estimate = entry.wall_ns + offset
            if entry.anchor_ns is None and upcoming is not None:
                estimate = min(estimate, upcoming.anchor_ns)
            last = max(last, estimate)
            times.append(last)
    return times, steps, unanchored_steps


def parse_display_handoff(lines: Iterable[str]) -> dict | None:
    """Keep the initial commit separate from subsequent atomic updates."""
    stolen = mode = duration_us = psr = None
    deferred = False
    stalls = []
    atomic_count = 0
    if isinstance(lines, str):
        lines = lines.splitlines()
    for line in lines:
        if "kms: boot fb preserved from stolen memory" in line:
            stolen = True
        elif "falling back to zeroed placeholder" in line:
            stolen = False
        if "kms: K4 deferred:" in line:
            deferred = True
        if duration_us is None and (commit := KMS_COMMIT.search(line)):
            duration_us = int(commit[1])
        if mode is None and (committed := KMS_COMMITTED.search(line)):
            mode, psr = committed[1], int(committed[2])
        atomic = KMS_ATOMIC.search(line)
        if atomic:
            atomic_count += 1
            us = int(atomic[1])
            if us >= STALL_US:
                stalls.append({"us": us, "line": line.strip()})
    if stolen is None and mode is None and duration_us is None and not deferred and not atomic_count:
        return None
    return {
        "boot_fb_stolen": stolen, "initial_commit_mode": mode, "duration_us": duration_us,
        "psr": psr, "k4_deferred": deferred,
        "kms_atomic_count": atomic_count, "kms_atomic_stalls": stalls,
    }


def post_login(entries: list[Entry], times: list[int], frame_index: int | None,
               milestones: dict) -> dict | None:
    """Estimate TTI from the latest of each component's first ready signals."""
    frame = times[frame_index] if frame_index is not None else None
    ready = {}
    delays = []
    counts = dict.fromkeys(WS_TIMEOUTS, 0)
    counts[CONNECTION_KEY] = 0
    observed = False
    for i in range(frame_index or 0, len(entries)):
        entry = entries[i]
        if entry.process == "WindowServer":
            observed = True
            if match := RENDER_DELAY.search(entry.message):
                delays.append(Decimal(match[1]))
            for name, marker in WS_TIMEOUTS.items():
                if marker in entry.message:
                    counts[name] += 1
        elif entry.process == CONNECTION_CLIENT:
            counts[CONNECTION_KEY] += 1
        elif entry.ready and entry.ready not in ready:
            ready[entry.ready] = times[i]
            milestones[entry.ready] = {"t_mono_s": times[i] / NS, "line": entry.line}
    if not observed and not ready and not counts[CONNECTION_KEY]:
        return None
    last = max(ready, key=ready.get, default=None)
    return {
        "tti_marker": last,
        "fcp_to_tti_s": (ready[last] - frame) / NS if frame is not None and last else None,
        "render_server_delays": {
            "count": len(delays), "total_s": float(sum(delays)), "max_s": float(max(delays, default=0)),
        },
        **counts,
    }


def analyze(lines: Iterable[str], disp_lines: Iterable[str] = ()) -> dict:
    entries = parse_log(lines)
    # A live window can contain the tail of an earlier boot (or two boots within window-sec).
    # Keep the first pmap_startup line of the latest boot cluster.
    pmap = None
    last_pmap_wall = None
    for i, e in enumerate(entries):
        if e.kernel and PMAP.search(e.message):
            if pmap is None or (last_pmap_wall is not None and abs(e.wall_ns - last_pmap_wall) > NS):
                pmap = i
            last_pmap_wall = e.wall_ns
    if pmap is not None:
        entries = entries[pmap:]
    entries, steps = correct_clock_steps(entries)
    times, rollbacks, unanchored_steps = synchronize(entries)
    steps.extend(-gap for gap in rollbacks)
    anchors = sum(e.anchor_ns is not None for e in entries)
    milestones = {}
    early_publications = {}
    switches = []
    seen_switches: set[tuple[int, str, int]] = set()
    starts = {}
    frame_index = None
    previous_kernel = None
    gap_ns = None
    gap = None
    for i, (entry, ns) in enumerate(zip(entries, times)):
        if entry.process not in ("kernel", "NMXAccel"):
            continue
        if entry.kernel and "::start took " in entry.message:
            start = DRIVER_START.search(entry.message)
            if start:
                driver, ms = start["driver"], int(start["ms"])
                starts[driver, ms, ns] = {"driver": driver, "ms": ms, "t_mono_s": ns / NS}

        if entry.kernel and "got_boot_device" not in milestones:
            if previous_kernel is not None:
                delta = ns - times[previous_kernel]
                if gap_ns is None or delta > gap_ns:
                    gap_ns = delta
                    gap = {"before": entries[previous_kernel].line, "after": entry.line,
                           "flagged": delta > NS}
            previous_kernel = i

        for name, pattern in MILESTONES.items():
            if name in milestones:
                continue
            match = pattern.search(entry.message)
            if match:
                event = {"t_mono_s": ns / NS, "line": entry.line}
                if name == "accel_boot_armed_ready":
                    event["ready_ms"] = float(match[1])
                if name == "first_atomic_desktop_frame":
                    event["duration_us"] = int(match[1])
                    frame_index = i
                milestones[name] = event

        published = PUBLISH.search(entry.message)
        if published:
            name = published[1].lower() + "_published"
            event = {"t_mono_s": ns / NS, "line": entry.line}
            if "const_data_ro" in milestones:
                milestones.setdefault(name, event)
            else:
                early_publications[name] = event

        if frame_index is not None and ns - times[frame_index] <= 15 * NS:
            switch = SWITCH.search(entry.message)
            if switch:
                key = (int(switch[3]), switch[1], int(switch[2]))
                if key not in seen_switches:
                    seen_switches.add(key)
                    switches.append({"t_mono_s": ns / NS, "layout": switch[1],
                                     "us": int(switch[2]), "switch": int(switch[3])})

    for name, event in early_publications.items():
        milestones.setdefault(name, event)
    handoff = parse_display_handoff(disp_lines)
    login = post_login(entries, times, frame_index, milestones)
    if not (milestones or starts or handoff or steps or login or anchors >= 2
            or any(e.adjust_ns is not None for e in entries)):
        return {"status": "unavailable", "reason": "no boot milestones in compact log"}
    if "got_boot_device" not in milestones:
        gap_ns = gap = None
    step = max(steps, key=abs, default=0)
    return {
        "status": "ok",
        "origin": "pmap_startup" if pmap is not None else (
            "monotonic_anchor" if anchors else "first_record"
        ),
        "anchor_count": anchors,
        "milestones": dict(sorted(milestones.items(), key=lambda item: item[1]["t_mono_s"])),
        "wall_clock_step_s": abs(step) / NS,
        "wall_clock_step_direction": "forward" if step > 0 else "backward" if step < 0 else "none",
        "wall_clock_step_signed_s": step / NS,
        "unanchored_steps": unanchored_steps,
        "early_kernel_max_gap_s": gap_ns / NS if gap_ns is not None else None,
        "early_kernel_max_gap": gap,
        "slow_driver_starts": sorted(starts.values(), key=lambda s: -s["ms"])[:10],
        "display_handoff": handoff,
        "post_login": login,
        "layout_switches": switches,
        "layout_summary": {
            "count": len(switches),
            "max_us": max((s["us"] for s in switches), default=None),
            "stalls": [s for s in switches if s["us"] >= STALL_US],
        },
    }


def waterfall(report: dict) -> str:
    if report["status"] != "ok":
        return "boot_timeline: unavailable (" + report["reason"] + ")"
    rows = [f"boot_timeline: origin={report['origin']} anchors={report['anchor_count']} "
            f"wall_clock_step_s={report['wall_clock_step_s']:.3f} {report['wall_clock_step_direction']}"]
    if report["unanchored_steps"]:
        rows.append("  Unanchored clock step: elapsed time across the jump is a lower bound.")
    if report["milestones"]:
        rows.append("  mono(s)  delta(s)  milestone")
    previous = 0
    for name, event in report["milestones"].items():
        t = event["t_mono_s"]
        detail = ""
        if "ready_ms" in event:
            detail = f" ({event['ready_ms']:g} ms)"
        if "duration_us" in event:
            detail = f" ({event['duration_us']} us)"
        rows.append(f"{t:9.3f} {t - previous:9.3f}  {name}{detail}")
        previous = t
    gap = report["early_kernel_max_gap"]
    if gap:
        flag = " (>1s)" if gap["flagged"] else ""
        rows.append(f"early_kernel_max_gap_s={report['early_kernel_max_gap_s']:.3f}{flag}")
        if gap["flagged"]:
            rows.extend([f"  before: {gap['before']}", f"  after:  {gap['after']}"])
    if report["slow_driver_starts"]:
        rows.append("slow_driver_starts:")
        for start in report["slow_driver_starts"]:
            rows.append(f"  {start['t_mono_s']:.3f}s  {start['driver']}  {start['ms']} ms")
    handoff = report["display_handoff"]
    if handoff:
        fb = {True: "stolen", False: "placeholder", None: "unknown"}[handoff["boot_fb_stolen"]]
        stalls = handoff["kms_atomic_stalls"]
        duration = handoff["duration_us"] if handoff["duration_us"] is not None else "-"
        psr = handoff["psr"] if handoff["psr"] is not None else "-"
        rows.append(f"display_handoff: boot_fb={fb} commit={handoff['initial_commit_mode'] or '-'} "
                    f"duration_us={duration} psr={psr} "
                    f"k4_deferred={handoff['k4_deferred']}")
        if handoff["kms_atomic_count"]:
            peak = max((s["us"] for s in stalls), default="-")
            rows.append(f"  kms_atomic_stalls>=50ms={len(stalls)} max_us={peak} "
                        f"observed={handoff['kms_atomic_count']}")
    summary = report["layout_summary"]
    if "first_atomic_desktop_frame" in report["milestones"]:
        peak = summary["max_us"] if summary["count"] else "-"
        rows.append(f"layout_switches (15s): count={summary['count']} max_us={peak} "
                    f"stalls>=50ms={len(summary['stalls'])}")
        for stall in summary["stalls"]:
            rows.append(f"  {stall['t_mono_s']:.3f}s  switch {stall['switch']} "
                        f"{stall['layout']} {stall['us']} us")
    if login := report.get("post_login"):
        window = "FCP to log end" if "first_atomic_desktop_frame" in report["milestones"] else "full log, FCP n/a"
        tti = login["fcp_to_tti_s"]
        estimate = f"{tti:.3f} ({login['tti_marker']})" if tti is not None else "n/a"
        rows.append(f"post_login ({window}): fcp_to_tti_s={estimate} (proxy)")
        delays = login["render_server_delays"]
        rows.append(f"  render_server_delays: count={delays['count']} "
                    f"total_s={delays['total_s']:.3f} (TBT proxy) max_s={delays['max_s']:.3f}")
        rows.append("  " + " ".join(f"{key}={login[key]}" for key in (*WS_TIMEOUTS, CONNECTION_KEY)))
    return "\n".join(rows)


def live_log(window_sec: int) -> str:
    def read(*args: str) -> str:
        return subprocess.check_output(args, text=True, errors="replace", timeout=15,
                                       stderr=subprocess.DEVNULL)

    boot = read("/usr/sbin/sysctl", "-n", "kern.boottime")
    match = re.search(r"\bsec\s*=\s*(\d+)", boot)
    if not match:
        raise ValueError("invalid kern.boottime")
    epoch = int(match[1])
    fmt = "%Y-%m-%d %H:%M:%S"
    # A single filtered query preserves emission order across clock steps.
    predicates = ['process == "kernel"', 'process == "NMXAccel"']
    for process, marker in [
        *READY.values(),
        ("timed", "cmd,apply,src,settimeofday"),
        ("WindowServer", "Render::Server callback delayed by"),
        *(("WindowServer", marker) for marker in WS_TIMEOUTS.values()),
        (CONNECTION_CLIENT, "New connection"),
    ]:
        predicates.append(f'(process == "{process}" AND eventMessage CONTAINS "{marker}")')
    return read("/usr/bin/log", "show", "--style", "compact", "--info",
                "--start", datetime.fromtimestamp(epoch - window_sec).strftime(fmt),
                "--end", datetime.fromtimestamp(epoch + window_sec).strftime(fmt),
                "--predicate", " OR ".join(predicates))


def live_display_log() -> str:
    try:
        return subprocess.check_output(("/usr/sbin/sysctl", "-n", "debug.xegfx_disp"),
                                       text=True, errors="replace", timeout=3, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-log", metavar="FILE", help="one boot from log show --style compact")
    source.add_argument("--live", action="store_true", help="query the current boot read-only")
    parser.add_argument("--disp-log", metavar="FILE", help="debug.xegfx_disp dump for --from-log")
    parser.add_argument("--window-sec", type=int, help="seconds either side of kern.boottime (default 90)")
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args()
    if args.disp_log and args.live:
        parser.error("--disp-log requires --from-log")
    if args.window_sec is not None and (not args.live or args.window_sec <= 0):
        parser.error("--window-sec requires --live and a positive integer")

    rc = 0
    if args.live:
        try:
            lines = live_log(args.window_sec or 90)
        except subprocess.CalledProcessError as exc:
            command = exc.cmd[0] if isinstance(exc.cmd, (list, tuple)) else exc.cmd
            report = {"status": "unavailable", "reason": f"{command} exited {exc.returncode}"}
        except (OSError, ValueError, OverflowError, subprocess.SubprocessError) as exc:
            report = {"status": "unavailable", "reason": f"live query failed ({type(exc).__name__})"}
        else:
            report = analyze(lines.splitlines(), live_display_log())
    else:
        try:
            disp_lines = []
            if args.disp_log:
                with open(args.disp_log, encoding="utf-8", errors="replace") as stream:
                    disp_lines = stream.readlines()
            with open(args.from_log, encoding="utf-8", errors="replace") as stream:
                report = analyze(stream, disp_lines)
        except OSError as exc:
            report = {"status": "unavailable", "reason": exc.strerror}
            rc = 1
    print(json.dumps(report, ensure_ascii=False) if args.json else waterfall(report))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
