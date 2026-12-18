#!/usr/bin/env python3
"""Zero-observer-effect desktop UX capture + iPhone 240fps slow-motion analyzer.

Two subcommands:
  capture   Hide chat/terminal windows, flash a corner clapperboard before/after
            a quiet measurement window (window is orderedOut during capture),
            and log debug.nvaccel_iop_xe_tl without screenshots or stackshots.
  analyze   Verify a 240fps iPhone .mov (directly or from iCloud Drive), extract
            OLED-PWM-immune physical display changes (MsBetweenDisplayChange,
            Hitch Time Ratio, MissedVsyncsMax), and optionally align freezes
            against a capture session's driver timeline for attribution.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from frame_timeline import _nearest_rank, parse_tl_lines, summarize_rows  # noqa: E402

DEFAULT_ICLOUD_DIR = (
    Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "flmh-ux-capture"
)
DEFAULT_LOG_DIR = Path.home() / "Library" / "Logs" / "flmh-ux"
DEFAULT_CACHE_DIR = Path.home() / "Library" / "Caches" / "flmh-ux"
VIDEO_EXTS = {".mov", ".mp4", ".m4v"}

CLAPPER_SWIFT = r"""
import AppKit
import Darwin
import Foundation

func monoNs() -> UInt64 {
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW)
}

let args = CommandLine.arguments
let countdownSec = args.count > 1 ? (Double(args[1]) ?? 5.0) : 5.0
let durationSec = args.count > 2 ? (Double(args[2]) ?? 15.0) : 15.0
let corner = args.count > 3 ? args[3] : "top-left"
let flashMs = 140.0

let app = NSApplication.shared
app.setActivationPolicy(.accessory)

guard let screen = NSScreen.main else {
    fputs("ERROR: no main screen\n", stderr)
    exit(1)
}
let sf = screen.frame
let size: CGFloat = 96.0
let margin: CGFloat = 18.0
let x: CGFloat = corner.contains("right") ? (sf.maxX - size - margin) : (sf.minX + margin)
let y: CGFloat = corner.contains("bottom") ? (sf.minY + margin) : (sf.maxY - size - margin)

let win = NSWindow(
    contentRect: NSRect(x: x, y: y, width: size, height: size),
    styleMask: [.borderless],
    backing: .buffered,
    defer: false
)
win.level = .screenSaver
win.isOpaque = true
win.ignoresMouseEvents = true
win.hasShadow = false
win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
win.backgroundColor = NSColor.black
let label = NSTextField(labelWithString: "\(Int(ceil(countdownSec)))")
label.frame = NSRect(x: 0, y: 20, width: size, height: 56)
label.alignment = .center
label.font = NSFont.monospacedDigitSystemFont(ofSize: 42, weight: .bold)
label.textColor = NSColor.white
win.contentView?.addSubview(label)
win.orderFrontRegardless()

func flushWin(_ color: NSColor, text: String = "") {
    label.stringValue = text
    label.isHidden = text.isEmpty
    win.backgroundColor = color
    win.display()
    CATransaction.flush()
}

flushWin(.black, text: "\(Int(ceil(countdownSec)))")
print("ready_mono_ns=\(monoNs())")
fflush(stdout)

let totalTicks = max(0, Int(floor(countdownSec)) - 1)
for tick in 1...max(1, totalTicks) {
    let rem = Int(ceil(countdownSec)) - tick
    if rem > 0 {
        DispatchQueue.main.asyncAfter(deadline: .now() + Double(tick)) {
            flushWin(.black, text: "\(rem)")
        }
    }
}

DispatchQueue.main.asyncAfter(deadline: .now() + countdownSec) {
    flushWin(.white)
    print("start_flash_mono_ns=\(monoNs())")
    fflush(stdout)
    DispatchQueue.main.asyncAfter(deadline: .now() + flashMs / 1000.0) {
        win.orderOut(nil)
        print("window_hidden_mono_ns=\(monoNs())")
        fflush(stdout)
    }
}

DispatchQueue.main.asyncAfter(deadline: .now() + countdownSec + durationSec) {
    label.isHidden = true
    win.backgroundColor = .white
    win.orderFrontRegardless()
    win.display()
    CATransaction.flush()
    print("end_flash_mono_ns=\(monoNs())")
    fflush(stdout)
    DispatchQueue.main.asyncAfter(deadline: .now() + flashMs / 1000.0) {
        win.orderOut(nil)
        app.terminate(nil)
    }
}

app.run()
"""


def _sysctl(key: str) -> str:
    try:
        r = subprocess.run(["sysctl", "-n", key], capture_output=True, text=True, timeout=2)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def _ws_cputime_sec() -> float | None:
    try:
        r = subprocess.run(
            ["ps", "-A", "-o", "comm=,time="], capture_output=True, text=True, timeout=2
        )
        if r.returncode != 0:
            return None
        for ln in r.stdout.splitlines():
            parts = ln.strip().rsplit(None, 1)
            if len(parts) == 2 and parts[0].endswith("WindowServer"):
                t = parts[1]
                hms = t.split(":")
                if len(hms) == 2:
                    return int(hms[0]) * 60.0 + float(hms[1])
                if len(hms) == 3:
                    return int(hms[0]) * 3600.0 + int(hms[1]) * 60.0 + float(hms[2])
    except Exception:
        return None
    return None


def _ensure_clapper(cache_dir: Path) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    src = cache_dir / "flmh-clapper.swift"
    bin_path = cache_dir / "flmh-clapper"
    need_build = not bin_path.exists()
    if not src.exists() or src.read_text(encoding="utf-8") != CLAPPER_SWIFT:
        src.write_text(CLAPPER_SWIFT, encoding="utf-8")
        need_build = True
    if need_build:
        r = subprocess.run(
            ["swiftc", "-O", str(src), "-o", str(bin_path)],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(f"failed to compile flmh-clapper: {r.stderr.strip()}")
    return bin_path


def _hide_observer_apps() -> list[str]:
    script = (
        'tell application "System Events"\n'
        '  set targets to {"Alma", "Terminal", "iTerm2", "Warp", "Codex", "Visual Studio Code"}\n'
        '  set hiddenNames to {}\n'
        '  repeat with p in (every application process whose visible is true)\n'
        '    set n to name of p\n'
        '    if targets contains n then\n'
        '      try\n'
        '        set visible of p to false\n'
        '        set end of hiddenNames to n\n'
        '      end try\n'
        '    end if\n'
        '  end repeat\n'
        '  return hiddenNames\n'
        'end tell\n'
    )
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3)
        if r.returncode == 0 and r.stdout.strip():
            return [s.strip() for s in r.stdout.strip().split(",") if s.strip()]
    except Exception:
        pass
    return []


def cmd_capture(args: argparse.Namespace) -> int:
    icloud_dir = Path(os.environ.get("FLMH_ICLOUD_UX_DIR", str(DEFAULT_ICLOUD_DIR)))
    icloud_dir.mkdir(parents=True, exist_ok=True)
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    clapper = _ensure_clapper(DEFAULT_CACHE_DIR)
    hidden = _hide_observer_apps() if not args.no_hide else []

    print(
        f"[capture] label={args.label} countdown={args.countdown}s duration={args.duration}s "
        f"corner={args.corner} hidden={hidden or 'none'}",
        flush=True,
    )
    print(
        "[capture] Start iPhone 240fps Slo-Mo recording now; wait for the white corner flash.",
        flush=True,
    )

    flips0 = _sysctl("debug.xegfxaccel_iop_xe_flips")
    late0 = _sysctl("debug.xegfxaccel_iop_xe_late")
    ws_cpu0 = _ws_cputime_sec()

    proc = subprocess.Popen(
        [str(clapper), str(args.countdown), str(args.duration), args.corner],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    markers: dict[str, int] = {}
    tl_samples: list[dict[str, Any]] = []
    seen_total: int | None = None
    t_poll_start: float | None = None

    # Read clapper markers in a background thread-free non-blocking loop via select
    import select

    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    buf = ""
    next_poll = time.monotonic()

    while True:
        now = time.monotonic()
        wait = max(0.02, min(0.15, next_poll - now))
        rlist, _, _ = select.select([fd], [], [], wait)
        if rlist:
            chunk = os.read(fd, 4096).decode("utf-8", errors="replace")
            if chunk:
                buf += chunk
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    if "=" in line:
                        k, v = line.strip().split("=", 1)
                        try:
                            markers[k] = int(v)
                        except ValueError:
                            pass
                        if k == "start_flash_mono_ns":
                            t_poll_start = time.monotonic()
                            next_poll = t_poll_start + 0.2

        now = time.monotonic()
        if t_poll_start is not None and "end_flash_mono_ns" not in markers and now >= next_poll:
            tl_raw = _sysctl("debug.nvaccel_iop_xe_tl")
            t_rel_ms = round((now - t_poll_start) * 1000.0, 2)
            if tl_raw:
                total, rows = parse_tl_lines(tl_raw.splitlines())
                if total is not None:
                    if seen_total is None:
                        new_rows = rows[-10:] if rows else []
                    elif total > seen_total:
                        delta = total - seen_total
                        new_rows = rows[-delta:] if delta < len(rows) else rows
                    else:
                        new_rows = []
                    seen_total = total
                    tl_samples.append(
                        {
                            "t_rel_ms": t_rel_ms,
                            "total_frames": total,
                            "rows": [list(r) if r is not None else None for r in new_rows],
                        }
                    )
            next_poll = now + args.poll_sec

        if proc.poll() is not None:
            rem = proc.stdout.read()
            for line in (buf + rem).splitlines():
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    try:
                        markers[k] = int(v)
                    except ValueError:
                        pass
            break

    flips1 = _sysctl("debug.xegfxaccel_iop_xe_flips")
    late1 = _sysctl("debug.xegfxaccel_iop_xe_late")
    ws_cpu1 = _ws_cputime_sec()
    gt_info = _sysctl("debug.xegfx_gt")

    all_rows = [
        tuple(r) if isinstance(r, list) else None
        for s in tl_samples
        for r in s["rows"]
    ]
    driver_summary = summarize_rows(all_rows) if all_rows else {}

    ts = time.strftime("%Y%m%d-%H%M%S")
    out_path = log_dir / f"{ts}-{args.label}.json"
    ws_cpu_pct = None
    if ws_cpu0 is not None and ws_cpu1 is not None and args.duration > 0:
        ws_cpu_pct = round(100.0 * (ws_cpu1 - ws_cpu0) / (args.countdown + args.duration), 1)

    payload = {
        "schema": 1,
        "label": args.label,
        "timestamp": ts,
        "countdown_s": args.countdown,
        "duration_s": args.duration,
        "corner": args.corner,
        "markers": markers,
        "flips_start": flips0,
        "flips_end": flips1,
        "late_start": late0,
        "late_end": late1,
        "windowserver_cpu_pct": ws_cpu_pct,
        "gpu_gt": gt_info,
        "driver_summary": driver_summary,
        "timeline_batches": tl_samples,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"[capture] saved session: {out_path}")
    if driver_summary:
        print(
            "[capture] driver summary: "
            f"gap_p50={driver_summary.get('gap_p50_us')}us "
            f"gap_p95={driver_summary.get('gap_p95_us')}us "
            f"mark_p50={driver_summary.get('mark_p50_us')}us "
            f"mark_p95={driver_summary.get('mark_p95_us')}us "
            f"latch_p95={driver_summary.get('latch_p95_us')}us"
        )
    print(f"[capture] save iPhone 240fps .mov to iCloud Drive folder: {icloud_dir.name}/")
    print(
        f"[capture] next: python3 platform/tools/ux_slowmo.py analyze --latest-icloud --session {out_path}"
    )
    return 0


def _materialize_if_dataless(path: Path, timeout_s: float = 20.0) -> None:
    """Trigger macOS FileProvider / iCloud download if file exists as 0-block dataless entry."""
    try:
        st = path.stat()
    except OSError:
        return
    if st.st_size > 0 and st.st_blocks == 0:
        subprocess.run(["brctl", "download", str(path)], capture_output=True)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            time.sleep(0.5)
            try:
                if path.stat().st_blocks > 0:
                    return
            except OSError:
                break


def _resolve_video(video_arg: str | None, use_latest_icloud: bool) -> Path:
    if video_arg:
        p = Path(video_arg).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"video not found: {p}")
        _materialize_if_dataless(p)
        return p

    icloud_dir = Path(os.environ.get("FLMH_ICLOUD_UX_DIR", str(DEFAULT_ICLOUD_DIR)))
    if not use_latest_icloud:
        raise ValueError("pass a video path or --latest-icloud")
    if not icloud_dir.exists():
        raise FileNotFoundError(f"iCloud capture folder does not exist: {icloud_dir}")

    # Wake FileProvider directory listing non-intrusively if empty
    if not any(icloud_dir.iterdir()):
        subprocess.run(["open", "-g", str(icloud_dir)], capture_output=True)
        time.sleep(2.0)

    stubs = [p for p in icloud_dir.iterdir() if p.name.endswith(".icloud")]
    videos = [p for p in icloud_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS]

    if not videos and stubs:
        stub = max(stubs, key=lambda p: p.stat().st_mtime)
        subprocess.run(["brctl", "download", str(stub)], capture_output=True)
        raise FileNotFoundError(
            f"video is still an iCloud placeholder ({stub.name}); triggered brctl download, retry in a few seconds"
        )
    if not videos:
        raise FileNotFoundError(f"no .mov/.mp4 video found in {icloud_dir}")

    latest = max(videos, key=lambda p: p.stat().st_mtime)
    newer_stubs = [s for s in stubs if s.stat().st_mtime > latest.stat().st_mtime]
    if newer_stubs:
        print(
            f"[warn] newer iCloud placeholder still syncing: {newer_stubs[0].name} (analyzing {latest.name})",
            file=sys.stderr,
        )
    _materialize_if_dataless(latest)
    return latest


def _export_from_photos(filename: str) -> Path:
    """Export an unmodified original video from macOS Photos.app via AppleScript."""
    out_dir = DEFAULT_LOG_DIR / "originals"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_name = filename.replace('"', "").replace("\\", "")
    # Reuse already-exported unmodified original if present
    for cand in (out_dir / safe_name, out_dir / safe_name.upper(), out_dir / safe_name.lower()):
        if cand.exists() and cand.stat().st_size > 0:
            return cand
    subprocess.run(["open", "-g", "-a", "Photos"], capture_output=True)
    script = (
        f'set outDir to POSIX file "{out_dir}"\n'
        'tell application "Photos"\n'
        f'  set targets to (media items whose filename is "{safe_name}")\n'
        '  if (count of targets) = 0 then error "not found in Photos"\n'
        '  export targets to outDir with using originals\n'
        'end tell\n'
    )
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"Photos export failed for {safe_name}: {r.stderr.strip()}")
    for cand in (out_dir / safe_name, out_dir / safe_name.upper(), out_dir / safe_name.lower()):
        if cand.exists() and cand.stat().st_size > 0:
            return cand
    raise FileNotFoundError(f"exported file not found in {out_dir} for {safe_name}")


def _probe_pts_seconds(video: Path) -> list[float]:
    """Read exact per-frame presentation timestamps (seconds) for VFR accuracy."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "packet=pts_time",
        "-of",
        "csv=p=0",
        str(video),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return []
    pts: list[float] = []
    for ln in r.stdout.splitlines():
        tok = ln.strip().split(",", 1)[0]
        if not tok or tok == "N/A":
            continue
        try:
            pts.append(float(tok))
        except ValueError:
            pass
    pts.sort()
    return pts


def _probe_video(video: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames,duration",
        "-of",
        "json",
        str(video),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {r.stderr.strip()}")
    data = json.loads(r.stdout)
    streams = data.get("streams") or []
    if not streams:
        raise RuntimeError("no video stream found")
    s = streams[0]

    def parse_rate(val: str) -> float:
        if "/" in val:
            a, b = val.split("/", 1)
            return float(a) / float(b) if float(b) != 0 else 0.0
        return float(val) if val else 0.0

    avg_fps = parse_rate(s.get("avg_frame_rate", "0"))
    r_fps = parse_rate(s.get("r_frame_rate", "0"))
    return {
        "width": int(s.get("width", 0)),
        "height": int(s.get("height", 0)),
        "avg_fps": avg_fps,
        "r_fps": r_fps,
        "duration_s": float(s.get("duration", 0.0) or 0.0),
    }


def _strip_signature(frame: bytes, w: int, y0: int, y1: int, x0: int, x1: int) -> list[float]:
    """Row-normalized horizontal gradient signature (cancels horizontal OLED PWM bands)."""
    sig: list[float] = []
    span = x1 - x0
    for y in range(y0, y1):
        row_off = y * w
        row = frame[row_off + x0 : row_off + x1]
        mean = sum(row) / span
        denom = mean if mean > 16.0 else 16.0
        inv = 1.0 / denom
        for i in range(span - 1):
            sig.append((row[i + 1] - row[i]) * inv)
    return sig


def _corner_mean(frame: bytes, w: int, y0: int, y1: int, x0: int, x1: int) -> float:
    total = 0
    cnt = (y1 - y0) * (x1 - x0)
    for y in range(y0, y1):
        off = y * w
        total += sum(frame[off + x0 : off + x1])
    return total / cnt if cnt > 0 else 0.0


def _decode_signals(
    video: Path,
    roi: tuple[float, float, float, float] | None,
    clapper_corner: str,
) -> tuple[list[list[float]], list[float], int]:
    """Decode video via ffmpeg into 3 thin horizontal strip delta series + corner brightness."""
    w, h = 160, 90
    vf = f"scale={w}:{h}:flags=area,format=gray"
    if roi is not None:
        rx, ry, rw, rh = roi
        vf = f"crop=iw*{rw:.4f}:ih*{rh:.4f}:iw*{rx:.4f}:ih*{ry:.4f}," + vf

    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video),
        "-vf",
        vf,
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None

    frame_bytes = w * h
    # 3 thin horizontal strips (~11% height each, ~0.9ms OLED scanout -> no smear across 240fps)
    strips = [
        (24, 34, 24, 136),  # upper-mid
        (40, 50, 24, 136),  # center
        (56, 66, 24, 136),  # lower-mid
    ]
    if clapper_corner == "top-right":
        cbox = (2, 16, 134, 158)
    elif clapper_corner == "bottom-left":
        cbox = (74, 88, 2, 26)
    elif clapper_corner == "bottom-right":
        cbox = (74, 88, 134, 158)
    else:
        cbox = (2, 16, 2, 26)  # top-left

    prev_sigs: list[list[float] | None] = [None, None, None]
    deltas: list[list[float]] = [[], [], []]
    corner_luma: list[float] = []
    n_frames = 0

    while True:
        buf = proc.stdout.read(frame_bytes)
        if len(buf) < frame_bytes:
            break
        n_frames += 1
        corner_luma.append(_corner_mean(buf, w, *cbox))
        for idx, box in enumerate(strips):
            sig = _strip_signature(buf, w, *box)
            prev = prev_sigs[idx]
            if prev is None:
                deltas[idx].append(0.0)
            else:
                diff = sum(abs(a - b) for a, b in zip(sig, prev)) / len(sig)
                deltas[idx].append(diff)
            prev_sigs[idx] = sig

    err = proc.stderr.read().decode("utf-8", errors="replace").strip() if proc.stderr else ""
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg decode failed (rc={rc}): {err}")
    return deltas, corner_luma, n_frames


def _detect_clapper_flashes(
    luma: Sequence[float], fps: float, expected_dur_s: float | None
) -> tuple[int, int] | None:
    if len(luma) < int(fps * 1.5):
        return None
    med = statistics.median(luma)
    hi = max(luma)
    if hi - med < 45.0:
        return None
    thresh = med + 0.55 * (hi - med)
    runs: list[tuple[int, int]] = []
    in_run = False
    start = 0
    for i, v in enumerate(luma):
        if v >= thresh and not in_run:
            in_run = True
            start = i
        elif v < thresh and in_run:
            in_run = False
            runs.append((start, i - 1))
    if in_run:
        runs.append((start, len(luma) - 1))

    # Keep short crisp flashes (35ms .. 500ms)
    flashes = [
        r for r in runs if int(fps * 0.035) <= (r[1] - r[0] + 1) <= int(fps * 0.55)
    ]
    if len(flashes) < 2:
        return None
    if expected_dur_s is None:
        return flashes[0][0], flashes[-1][0]

    best_pair: tuple[int, int] | None = None
    best_err = float("inf")
    for i in range(len(flashes)):
        for j in range(i + 1, len(flashes)):
            dur = (flashes[j][0] - flashes[i][0]) / fps
            err = abs(dur - expected_dur_s)
            if err < best_err:
                best_err = err
                best_pair = (flashes[i][0], flashes[j][0])
    if best_pair is not None and best_err <= max(1.5, expected_dur_s * 0.15):
        return best_pair
    return None


def _extract_display_changes(
    deltas: Sequence[float],
    fps: float,
    panel_hz: float,
    start_idx: int,
    end_idx: int,
    threshold_override: float | None,
) -> tuple[list[int], float]:
    seg = list(deltas[start_idx:end_idx])
    if len(seg) < 10:
        return [], 0.0

    s_sorted = sorted(seg)
    n = len(s_sorted)
    # Quiet frames between refreshes dominate the lower half at 240fps watching <=120Hz.
    q25 = s_sorted[int(n * 0.25)]
    q40 = s_sorted[int(n * 0.40)]
    q95 = s_sorted[int(n * 0.95)]
    if q95 <= q25 * 1.5 and q95 < 0.015:
        return [], q40

    if threshold_override is not None:
        thresh = threshold_override
    else:
        # Robust noise floor from quiet lower 40% + margin toward active spikes
        quiet = s_sorted[: max(5, int(n * 0.40))]
        q_med = statistics.median(quiet)
        mad = statistics.median([abs(x - q_med) for x in quiet]) or (q_med * 0.15)
        floor = q_med + max(6.0 * mad, 0.008)
        ceil = q_med + 0.30 * max(0.0, q95 - q_med)
        thresh = max(floor, ceil)

    # Minimum spacing between distinct physical refreshes on panel_hz
    min_gap_frames = max(1, int(round((fps / panel_hz) * 0.65)))
    events: list[int] = []
    i = 0
    while i < len(seg):
        if seg[i] >= thresh:
            # Peak within local burst (handles 1-frame straddle of scanout)
            burst_end = min(len(seg), i + min_gap_frames + 1)
            onset = i
            if not events or (start_idx + onset - events[-1]) >= min_gap_frames:
                events.append(start_idx + onset)
            i = burst_end
        else:
            i += 1
    return events, thresh


def _fmt_ts(sec: float) -> str:
    m = int(sec // 60)
    s = sec - m * 60
    return f"{m:02d}:{s:06.3f}"


def _attribute_freeze(
    session: dict[str, Any],
    t_rel_start_ms: float,
    t_rel_end_ms: float,
    budget_ms: float,
) -> str:
    batches = session.get("timeline_batches") or []
    matched_rows: list[list[int]] = []
    for b in batches:
        bt = float(b.get("t_rel_ms", -1.0))
        if (t_rel_start_ms - 350.0) <= bt <= (t_rel_end_ms + 450.0):
            for r in b.get("rows") or []:
                if isinstance(r, list) and len(r) == 10 and r[9] == 1:
                    matched_rows.append(r)
    if not matched_rows:
        return "NO_DRIVER_ROWS (window outside polled timeline or idle)"

    max_gap_ms = max(r[0] for r in matched_rows) / 1000.0
    max_mark_ms = max(r[2] for r in matched_rows) / 1000.0
    max_latch_ms = max(r[4] for r in matched_rows) / 1000.0
    freeze_ms = t_rel_end_ms - t_rel_start_ms

    if max_gap_ms < budget_ms * 1.8 and max_mark_ms < budget_ms * 1.5 and freeze_ms > budget_ms * 2.5:
        tag = "DUPLICATE_CONTENT (driver kept flipping, pixels did not change)"
    elif max_mark_ms >= max(budget_ms * 1.5, freeze_ms * 0.45):
        tag = "GPU_OR_COMPOSITE_STALL (pop->mark spiked)"
    elif max_latch_ms >= max(budget_ms * 1.5, freeze_ms * 0.45):
        tag = "PRESENT_VBLANK_DELAY (arm->latch spiked)"
    else:
        tag = "APP_OR_COMPOSITOR_STARVATION (long gap with low mark wait)"

    return (
        f"{tag} [driver max_gap={max_gap_ms:.1f}ms, max_mark={max_mark_ms:.1f}ms, "
        f"max_latch={max_latch_ms:.1f}ms, n={len(matched_rows)}]"
    )


def cmd_analyze(args: argparse.Namespace) -> int:
    if args.from_photos:
        video = _export_from_photos(args.from_photos)
    else:
        video = _resolve_video(args.video, args.latest_icloud)
    info = _probe_video(video)
    avg_fps = info["avg_fps"] or info["r_fps"]
    r_fps = info["r_fps"] or avg_fps
    fps = avg_fps

    is_high_fps = (avg_fps >= 180.0) or (r_fps >= 200.0 and avg_fps >= 150.0)
    if not is_high_fps and not args.allow_low_fps:
        print(
            f"ERROR: {video.name} is {avg_fps:.2f} fps (r_fps={r_fps:.2f}). "
            "iCloud/chat likely transcoded your 240fps Slo-Mo into 30/60fps. "
            "Use --from-photos IMG_XXXX.MOV (exports unmodified original from Photos.app) "
            "or iPhone Share -> Options -> All Photos Data.",
            file=sys.stderr,
        )
        return 2

    pts_s = _probe_pts_seconds(video)
    session: dict[str, Any] | None = None
    expected_dur: float | None = None
    clapper_corner = args.corner
    if args.session:
        session = json.loads(Path(args.session).expanduser().read_text(encoding="utf-8"))
        expected_dur = float(session.get("duration_s", 0.0)) or None
        clapper_corner = session.get("corner", clapper_corner)

    roi = None
    if args.roi:
        parts = [float(x) for x in args.roi.split(",")]
        if len(parts) != 4:
            raise ValueError("--roi must be x,y,w,h in 0..1 normalized coords")
        roi = (parts[0], parts[1], parts[2], parts[3])

    deltas, corner_luma, n_frames = _decode_signals(video, roi, clapper_corner)
    use_vfr = len(pts_s) >= n_frames and n_frames > 1

    def frame_t(idx: int) -> float:
        if use_vfr:
            return pts_s[min(max(0, idx), len(pts_s) - 1)]
        return idx / fps

    clapper_pair = None
    if not args.no_clapper and args.start_sec is None and args.end_sec is None:
        clapper_pair = _detect_clapper_flashes(corner_luma, fps, expected_dur)

    if args.start_sec is not None:
        start_idx = next((i for i in range(n_frames) if frame_t(i) >= args.start_sec), 1)
    elif clapper_pair is not None:
        t_after = frame_t(clapper_pair[0]) + 0.22
        start_idx = next((i for i in range(clapper_pair[0], n_frames) if frame_t(i) >= t_after), clapper_pair[0] + 1)
    else:
        start_idx = 1

    if args.end_sec is not None:
        end_idx = next((i for i in range(start_idx, n_frames) if frame_t(i) >= args.end_sec), n_frames)
    elif clapper_pair is not None:
        t_before = frame_t(clapper_pair[1]) - 0.10
        end_idx = next((i for i in range(start_idx, n_frames) if frame_t(i) >= t_before), clapper_pair[1])
    else:
        end_idx = n_frames

    # Pick the strip with the cleanest activity (or user-selected strip)
    candidates = []
    for idx in range(3):
        ev, thr = _extract_display_changes(
            deltas[idx], fps, args.panel_hz, start_idx, end_idx, args.threshold
        )
        candidates.append((idx, ev, thr))

    if args.strip is not None:
        strip_idx, events, used_thr = candidates[args.strip]
    else:
        strip_idx, events, used_thr = max(candidates, key=lambda c: len(c[1]))

    print(f"=== Physical Display UX Analysis ({video.name}) ===")
    vfr_tag = f"VFR PTS (avg {avg_fps:.2f}, max {r_fps:.0f} fps)" if use_vfr else f"CFR {fps:.2f} fps"
    print(
        f"  capture stream      : {info['width']}x{info['height']} @ {vfr_tag} "
        f"({n_frames} frames, {info['duration_s']:.2f}s)"
    )
    if clapper_pair is not None:
        print(
            f"  clapperboard sync   : START={_fmt_ts(frame_t(clapper_pair[0]))} "
            f"END={_fmt_ts(frame_t(clapper_pair[1]))} "
            f"(span={frame_t(clapper_pair[1]) - frame_t(clapper_pair[0]):.2f}s)"
        )
    else:
        print(
            f"  analysis window     : {_fmt_ts(frame_t(start_idx))} .. {_fmt_ts(frame_t(end_idx - 1))} "
            "(no clapperboard sync)"
        )

    if len(events) < 3:
        print(
            f"  status              : insufficient display motion detected (events={len(events)}, strip={strip_idx}, thr={used_thr:.4f})"
        )
        return 1

    # Focus active motion span from first to last detected change using exact VFR PTS
    intervals_ms: list[tuple[int, int, float]] = []
    for a, b in zip(events[:-1], events[1:]):
        dt_ms = (frame_t(b) - frame_t(a)) * 1000.0
        # Ignore >max_gap_ms intentional user pauses between swipes when summarizing continuous motion
        if 0.0 < dt_ms <= args.max_gap_ms:
            intervals_ms.append((a, b, dt_ms))

    if not intervals_ms:
        print("  status              : no intervals under --max-gap-ms")
        return 1

    dts = sorted(x[2] for x in intervals_ms)
    dts_us = [int(round(v * 1000.0)) for v in dts]
    target_fps = args.target_fps or args.panel_hz
    budget_ms = 1000.0 / target_fps
    hitch_thresh_ms = budget_ms * 1.35

    active_s = sum(x[2] for x in intervals_ms) / 1000.0
    hitch_ms = sum(max(0.0, x[2] - budget_ms) for x in intervals_ms if x[2] > hitch_thresh_ms)
    hitch_ratio = hitch_ms / active_s if active_s > 0 else 0.0
    delayed_cnt = sum(1 for x in intervals_ms if x[2] > hitch_thresh_ms)
    delayed_pct = 100.0 * delayed_cnt / len(intervals_ms)
    over_50ms = sum(1 for x in intervals_ms if x[2] > 50.0)

    # Missed VSyncs per freeze
    missed_list = [
        max(0, int(round(x[2] / budget_ms)) - 1) for x in intervals_ms if x[2] > hitch_thresh_ms
    ]
    missed_max = max(missed_list) if missed_list else 0

    # 64-frame fixed-window Scroll Jank summary
    win_size = 64
    win_delayed_pcts = []
    win_missed_max = []
    for i in range(0, len(intervals_ms), win_size):
        chunk = intervals_ms[i : i + win_size]
        if len(chunk) < 16:
            continue
        wd = sum(1 for x in chunk if x[2] > hitch_thresh_ms)
        win_delayed_pcts.append(100.0 * wd / len(chunk))
        wm = max((max(0, int(round(x[2] / budget_ms)) - 1) for x in chunk), default=0)
        win_missed_max.append(wm)

    eff_fps = len(intervals_ms) / active_s if active_s > 0 else 0.0

    def p_ms(pct: int) -> float:
        v = _nearest_rank(dts_us, pct)
        return (v / 1000.0) if v is not None else float("nan")

    print(
        f"  active strip        : #{strip_idx} (n={len(intervals_ms)} display changes, "
        f"active={active_s:.2f}s, thr={used_thr:.4f})"
    )
    print(f"  target cadence      : {target_fps:.1f} fps (budget {budget_ms:.2f} ms, hitch > {hitch_thresh_ms:.2f} ms)")
    print(f"  displayed FPS       : {eff_fps:.1f} fps (true pixel changes/s, not driver submit rate)")
    print(
        f"  MsBetweenDisplayChg : p50={p_ms(50):.2f} ms | p90={p_ms(90):.2f} ms | "
        f"p95={p_ms(95):.2f} ms | p99={p_ms(99):.2f} ms | max={dts[-1]:.2f} ms"
    )
    print(
        f"  Hitch Time Ratio    : {hitch_ratio:.1f} ms/s "
        f"(total hitch {hitch_ms:.1f} ms across {active_s:.2f}s)"
    )
    print(
        f"  Scroll Jank         : {delayed_pct:.1f}% delayed ({delayed_cnt}/{len(intervals_ms)}), "
        f">50ms={over_50ms}, MissedVsyncsMax={missed_max} ticks ({dts[-1]:.1f} ms)"
    )
    if win_delayed_pcts:
        print(
            f"  64-frame windows    : worst delayed={max(win_delayed_pcts):.1f}%, "
            f"worst MissedVsyncsMax={max(win_missed_max)} ticks"
        )

    top_freezes = sorted(intervals_ms, key=lambda x: x[2], reverse=True)[:5]
    print("  Top 5 longest holds :")
    for rank, (fa, fb, dt_ms) in enumerate(top_freezes, 1):
        t_vid = frame_t(fa)
        missed = max(0, int(round(dt_ms / budget_ms)) - 1)
        line = f"    #{rank} video={_fmt_ts(t_vid)} hold={dt_ms:6.1f} ms (missed ~{missed} vsyncs)"
        if session is not None and clapper_pair is not None:
            t_rel_a = (frame_t(fa) - frame_t(clapper_pair[0])) * 1000.0
            t_rel_b = (frame_t(fb) - frame_t(clapper_pair[0])) * 1000.0
            attr = _attribute_freeze(session, t_rel_a, t_rel_b, budget_ms)
            line += f"\n       -> t_rel={t_rel_a/1000.0:5.2f}s | {attr}"
        print(line)

    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="iPhone 240fps physical UX benchmark & timeline aligner")
    sub = p.add_subparsers(dest="cmd", required=True)

    pc = sub.add_parser("capture", help="Run zero-observer-effect clapperboard + driver timeline session")
    pc.add_argument("--label", default="cuj", help="Session label (default: cuj)")
    pc.add_argument("--duration", type=float, default=15.0, help="Quiet capture seconds (default: 15)")
    pc.add_argument("--countdown", type=float, default=5.0, help="Countdown seconds before start flash (default: 5)")
    pc.add_argument(
        "--corner",
        default="top-left",
        choices=["top-left", "top-right", "bottom-left", "bottom-right"],
        help="Clapperboard flash corner (default: top-left)",
    )
    pc.add_argument("--poll-sec", type=float, default=0.4, help="Driver timeline poll interval seconds (default: 0.4)")
    pc.add_argument("--no-hide", action="store_true", help="Do not hide chat/terminal apps")
    pc.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="Directory for saved session JSON")
    pc.set_defaults(func=cmd_capture)

    pa = sub.add_parser("analyze", help="Analyze a 240fps iPhone .mov and optionally align with a capture session")
    pa.add_argument("video", nargs="?", help="Path to 240fps .mov/.mp4 video")
    pa.add_argument("--latest-icloud", action="store_true", help="Use newest video in iCloud Drive/flmh-ux-capture/")
    pa.add_argument("--from-photos", metavar="FILENAME", help="Export unmodified original from Photos.app (e.g. IMG_0977.MOV)")
    pa.add_argument("--session", help="Session JSON from `capture` for driver attribution")
    pa.add_argument("--panel-hz", type=float, default=120.0, help="Physical display refresh rate (default: 120)")
    pa.add_argument("--target-fps", type=float, default=None, help="Target content cadence (e.g. 60 for 60fps video; default: panel-hz)")
    pa.add_argument("--roi", help="Normalized crop x,y,w,h (e.g. 0.1,0.15,0.8,0.7)")
    pa.add_argument("--strip", type=int, choices=[0, 1, 2], default=None, help="Force horizontal strip index 0/1/2")
    pa.add_argument("--corner", default="top-left", choices=["top-left", "top-right", "bottom-left", "bottom-right"])
    pa.add_argument("--no-clapper", action="store_true", help="Disable automatic clapperboard sync detection")
    pa.add_argument("--start-sec", type=float, default=None, help="Manual analysis start time (seconds)")
    pa.add_argument("--end-sec", type=float, default=None, help="Manual analysis end time (seconds)")
    pa.add_argument("--max-gap-ms", type=float, default=1500.0, help="Ignore intentional idle pauses above this (default: 1500 ms)")
    pa.add_argument("--threshold", type=float, default=None, help="Override adaptive strip delta threshold")
    pa.add_argument("--allow-low-fps", action="store_true", help="Bypass >=200fps gate (debugging only)")
    pa.set_defaults(func=cmd_analyze)

    return p


def main(argv: Sequence[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
