"""Reproduce the long-GOP failure on an old library or verify a rebuilt VT kit."""
import argparse
from collections import deque
from fractions import Fraction
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

SIZES = [(3840, 3840), (3840, 2160), (2560, 2560), (2560, 1440), (1920, 1920), (1920, 1080)]
GOP = 10_000_000
TARGET = 5_242_880
LIMIT = 983_040
FPS = 60


def run(cmd, codec):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("INTELXEVENC_") and k != "INTELXE_ANV"}
    env.update(XEMTL_NO_VIDEOENC="1", XEMTL_NO_VIDEODEC="1", INTELXEVENC_CODECS=codec)
    result = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=180)
    print(*cmd[1:], f"rc={result.returncode}", result.stdout, sep=" ", flush=True)
    return result


def probe(binary, library, size, gop=GOP, codec="hevc", profile=None, error=None, case=None):
    profile = profile or ("HEVC_Main_AutoLevel" if codec == "hevc" else "H264_Main_AutoLevel")
    cmd = [binary, library, *map(str, size), str(gop), codec, profile]
    result = run(cmd + ([case] if case else []), codec)
    if error is None:
        result.check_returncode()
        if "hw=1 emitted=1 status=0" not in result.stdout:
            raise RuntimeError("Missing hardware output")
    elif result.returncode != 1 or f"status={error}" not in result.stdout:
        raise RuntimeError(f"Expected VT error {error}")
    elif case == "tight" and "hw=1 emitted=0 status=-12908" not in result.stdout:
        raise RuntimeError("Expected an explicit refusal without an oversized sample")
    elif error == -12915:
        value = gop.bit_length() - 4
        if (f"log2_max_pic_order_cnt_lsb_minus4 out of range: {value}," not in result.stdout
                or "Invalid data found when processing input" not in result.stdout):
            raise RuntimeError("Different failure from the original SPS overflow")


def window_peak(samples, seconds=1):
    # Decode timestamps may start below zero. Exclude the left endpoint exactly.
    window = deque()
    total = peak = 0
    for dts, size in samples:
        if size <= 0 or (window and dts <= window[-1][0]):
            raise RuntimeError("Invalid sample size or decode order")
        while window and dts - window[0][0] >= seconds:
            total -= window.popleft()[1]
        window.append((dts, size))
        total += size
        peak = max(peak, total)
    return peak


def check_row(output, frames=60, *, cbr=False, target=TARGET):
    if "encoder: io.github.yusufklncc.intelxe.videoencoder.hevc (hardware yes)" not in output:
        raise RuntimeError("Missing Xe hardware encoder")
    rows = [line.split() for line in output.splitlines() if line.startswith("scroll ")]
    if len(rows) != 1 or "set kVT" in output or "PrepareToEncodeFrames ->" in output:
        raise RuntimeError("Missing result or rejected VT property")
    row = rows[0]
    if len(row) < 14 or row[1] != f"{frames}/{frames}" or row[11:14] != ["sw", "0", "0"]:
        raise RuntimeError("Incomplete Apple software readback")
    if not all(math.isfinite(float(v)) and float(v) > 0 for v in row[6:11]):
        raise RuntimeError("Missing PSNR")
    samples = []
    for line in output.splitlines():
        if not line.startswith("sample "):
            continue
        index, value, scale, size = map(int, line.split()[1:])
        if index != len(samples) or scale <= 0:
            raise RuntimeError("Invalid sample index or timebase")
        samples.append((Fraction(value, scale), size))
    if len(samples) != frames:
        raise RuntimeError("Missing per-sample decode times or sizes")
    peak = window_peak(samples)
    if not cbr and peak > LIMIT:
        raise RuntimeError(f"DataRateLimits exceeded: {peak} > {LIMIT} bytes in one second")
    if any(t - samples[0][0] != Fraction(i, FPS) for i, (t, _) in enumerate(samples)):
        raise RuntimeError("Unexpected decode cadence")
    total = sum(size for _, size in samples)
    if re.findall(r"\bbytes=(\d+)", output) != [str(total)]:
        raise RuntimeError("Sample bytes do not match encoder statistics")
    rate = total * 8 * FPS / frames
    if abs(rate / 1000 - int(row[3])) > 0.5:
        raise RuntimeError("Reported rate does not match sample bytes")
    # Regression thresholds for this deterministic scroll fixture only.
    # ConstantBitRate is mutually exclusive with DataRateLimits.
    if abs(rate / target - 1) > (0.05 if cbr else 0.15):
        raise RuntimeError(f"Rate {rate} failed to track target {target}")
    print(f"target={target} actual={rate:.0f} peak_1s={peak} B "
          f"cap={'CBR' if cbr else LIMIT} B", flush=True)


def check_headers(trace, realtime, gop, frames=60):
    def values(field):
        return [int(v) for v in re.findall(r"\b" + re.escape(field) + r"\s+[01]+ = (\d+)", trace)]

    widths = values("log2_max_pic_order_cnt_lsb_minus4")
    expected = min(12, max(0, (gop - 1).bit_length() - 4))
    if not widths or set(widths) != {expected}:
        raise RuntimeError(f"Invalid SPS POC width {widths}")
    reorder = values("sps_max_num_reorder_pics[0]")
    poc = values("slice_pic_order_cnt_lsb")
    positive = values("num_positive_pics")
    # ANV emits low-delay B slices even for P requests. Require the actual
    # dependency graph and coded order to be forward-only in real-time mode.
    if realtime:
        if set(reorder) != {0} or poc != list(range(1, frames)) or positive != [0] * (frames - 1):
            raise RuntimeError("Unexpected reordering or future HEVC reference")
    elif not any(reorder) or not any(positive) or poc == sorted(poc):
        raise RuntimeError("Missing HEVC reorder coverage")
    print(f"POC bits={expected+4} reorder={max(reorder)} future_refs={max(positive)} "
          f"B_slices={values('slice_type').count(0)}", flush=True)


def readback(kit, size, scratch, *, ten=False, cbr=False, realtime=True, gop=GOP, target=TARGET):
    count = FPS * 2
    cmd = [kit / "vtencq", "--lib", kit / "libintelxevenc.dylib", "--codec", "hevc",
           "--size", "%dx%d" % size, "--fps", str(FPS), "--frames", str(count), "--decoder", "sw",
           "--patterns", "scroll", "--keyint", str(gop), "--bitrate", str(target), "--dump", scratch]
    cmd += ["--cbr"] if cbr else ["--peak", str(LIMIT * 8)]
    if ten:
        cmd.append("--10bit")
    if realtime:
        cmd += ["--realtime", "--noreorder"]
    stream = scratch / "scroll.hevc"
    stream.unlink(missing_ok=True)
    result = run(cmd, "hevc")
    result.check_returncode()
    check_row(result.stdout, count, cbr=cbr, target=target)
    probe_result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "frame=pict_type,pix_fmt",
                                   "-of", "csv=p=0", stream], capture_output=True, text=True,
                                  check=True, timeout=120)
    frames = [line.split(",") for line in probe_result.stdout.splitlines() if line]
    pix = "yuv420p10le" if ten else "yuv420p"
    if (probe_result.stderr or len(frames) != count or any(pix not in f for f in frames)
            or (not realtime and not any("B" in f for f in frames))):
        raise RuntimeError(f"Unexpected frames {frames}, {probe_result.stderr}")
    trace = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", stream, "-c", "copy",
                            "-bsf:v", "trace_headers", "-f", "null", "-"], text=True,
                           capture_output=True, timeout=60, check=True)
    check_headers(trace.stderr, realtime, gop, count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--baseline", action="store_true", help="require the original failure")
    args = parser.parse_args()
    kit = args.kit.resolve()
    lib = kit / "libintelxevenc.dylib"
    hd = (1920, 1080)
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder)
        binary = scratch / "vt_open"
        subprocess.run(["clang", "-fobjc-arc", Path(__file__).with_name("vt_open.m"),
                        "-framework", "VideoToolbox", "-framework", "CoreMedia", "-framework",
                        "CoreVideo", "-framework", "Foundation", "-o", binary], check=True)
        failure = -12915 if args.baseline else None
        for size in SIZES:
            probe(binary, lib, size, error=failure)
            probe(binary, lib, size, codec="h264")
        probe(binary, lib, hd, 65535)
        probe(binary, lib, hd, 65536, error=failure)
        if args.baseline:
            return
        probe(binary, lib, (4160, 1080), error=-12908)
        probe(binary, lib, hd, profile="HEVC_Main42210_AutoLevel", error=-12902)
        probe(binary, lib, hd, profile="HEVC_Main10_AutoLevel", error=-12902)
        probe(binary, lib, hd, case="tight", error=-12908)
        probe(binary, lib, hd, case="conflict", error=-12900)
        probe(binary, lib, hd, case="limits-only")
        probe(binary, lib, hd, codec="h264", profile="H264_High_3_1", error=-12902)
        for profile in ("H264_Main_4_2", "H264_Baseline_AutoLevel", "H264_ConstrainedHigh_AutoLevel"):
            probe(binary, lib, hd, codec="h264", profile=profile)
        for size in SIZES:
            readback(kit, size, scratch)
        for size in SIZES:
            readback(kit, size, scratch, cbr=True)
        readback(kit, hd, scratch, gop=120, target=1_500_000)
        readback(kit, hd, scratch, gop=120, target=15_000_000, cbr=True)
        readback(kit, hd, scratch, ten=True)
        for ten in (False, True):
            readback(kit, hd, scratch, ten=ten, realtime=False, gop=120)


if __name__ == "__main__":
    main()
