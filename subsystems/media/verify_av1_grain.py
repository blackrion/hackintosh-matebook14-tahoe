"""Opt-in macOS hardware test. Run in a scratch directory with the unpacked VT kit.

No installation. vtdec registers the candidate only in its own process.
The checksum pass reads the delivered CVPixelBuffer, never the decoded DPB.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile

FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
DEC = "libintelxeav1dec.dylib"


def trace(clip, frames):
    return subprocess.check_output(
        ["ffmpeg", "-hide_banner", "-i", clip, "-frames:v", str(frames), "-c", "copy",
         "-bsf:v", "trace_headers", "-f", "null", "-"], stderr=subprocess.STDOUT, text=True)


def restricted(clip, dest):
    # Change only fixed-size syntax in the first frame OBU of our libaom clip.
    # Check both the original and reparsed fields before using it as a vector.
    info = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v",
                                    "-show_entries", "packet=pos", "-of", "csv=p=0", clip], text=True)
    data = bytearray(Path(clip).read_bytes())
    start = int(info.splitlines()[0])
    assert data[start] == 0x0a and data[start+1] < 128
    start += 2 + data[start+1]
    assert data[start] == 0x32
    fields = dict(cb_mult=61, cb_luma_mult=241, cb_offset=294,
                  cr_mult=208, cr_luma_mult=96, cr_offset=315,
                  overlap_flag=0, clip_to_restricted_range=1)
    header = trace(clip, 1)
    for name, value in fields.items():
        m = re.search(r"(\d+)\s+" + name + r"\s+([01]+) =", header)
        offset, old = int(m[1]), m[2]
        for j, bit in enumerate(f"{value:0{len(old)}b}"):
            pos = start + (offset+j)//8
            mask = 128 >> ((offset+j) % 8)
            assert bool(data[pos] & mask) == (old[j] == "1")
            data[pos] = (data[pos] & ~mask) | (int(bit)*mask)
    Path(dest).write_bytes(data)
    parsed = trace(dest, 1)
    for name, value in fields.items():
        assert re.search(rf"\b{name}\s+[01]+ = {value}\b", parsed)


def fixtures(depth, reuse):
    fmt, output = ("yuv420p", "nv12") if depth == 8 else ("yuv420p10le", "p010le")

    def encode(name, size, n, mode, speed=6):
        if reuse and Path(name + ".mp4").is_file():
            return
        grain = ["-aom-params", f"film-grain-test={mode}"] if mode else []
        subprocess.run([*FF, "-f", "lavfi", "-i", f"testsrc2=s={size}:r=60,format={fmt}",
                        "-frames:v", str(n), "-c:v", "libaom-av1", "-threads", "6", "-cpu-used",
                        str(speed), "-crf", "32", "-g", "60", "-auto-alt-ref", "1", "-lag-in-frames",
                        "25", "-row-mt", "1", "-tile-columns", "1", *grain, name + ".mp4"], check=True)

    for mode in (4, 15):
        encode(f"edge-{depth}-{mode}", "70x66", 12, mode)
    restricted(f"edge-{depth}-4.mp4", f"limited-{depth}.mp4")
    encode(f"360-{depth}", "640x360", 72, 4, 5)
    encode(f"plain-{depth}", "640x360", 12, 0)
    encode(f"tail-{depth}", "640x360", 18, 15)
    header = trace(f"360-{depth}.mp4", 72)
    redisplay = len(re.findall(r"show_existing_frame\s+1 = 1", header))
    hidden = len(re.findall(r"\bshow_frame\s+0 = 0", header))
    print(depth, "bit hidden", hidden, "redisplay", redisplay, flush=True)
    assert hidden and redisplay
    playlist = Path(f"list-{depth}")
    playlist.write_text("".join(f"file {name}-{depth}.mp4\n" for name in ("360", "plain", "tail")))
    subprocess.run([*FF, "-f", "concat", "-safe", "0", "-i", playlist, "-c", "copy",
                    f"toggle-{depth}.mp4"], check=True)
    for w, h in ((1920, 1080), (3840, 2160)):
        encode(f"{h}-{depth}", f"{w}x{h}", 120, 4, 8)
    for clip in (f"edge-{depth}-4", f"edge-{depth}-15", f"limited-{depth}", f"360-{depth}",
                 f"plain-{depth}", f"toggle-{depth}", f"1080-{depth}", f"2160-{depth}"):
        for flag in ("0", "1"):
            subprocess.run([*FF, "-c:v", "libdav1d", "-filmgrain", flag, "-i", clip + ".mp4",
                            "-pix_fmt", output, "-fps_mode", "passthrough", "-f", "framemd5",
                            f"{clip}.{flag}.md5"], check=True)


def shared_fixtures(reuse):
    encoders = {
        "h264": ["-c:v", "libx264", "-bf", "0", "-preset", "veryfast"],
        "hevc": ["-c:v", "libx265", "-tag:v", "hvc1", "-preset", "veryfast",
                 "-x265-params", "bframes=0:pools=2:log-level=error"],
        "vp9": ["-c:v", "libvpx-vp9", "-row-mt", "1", "-speed", "5"],
    }
    for codec, options in encoders.items():
        clip = f"shared-{codec}"
        if not (reuse and Path(clip + ".mp4").is_file()):
            subprocess.run([*FF, "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-frames:v", "24",
                            *options, clip + ".mp4"], check=True)
        subprocess.run([*FF, "-i", clip + ".mp4", "-pix_fmt", "nv12", "-f", "framemd5",
                        clip + ".1.md5"], check=True)
        yield clip


def validation_kit(kit, sdk, icd, folder):
    # The decoder normally calls the ICD directly, bypassing VK_INSTANCE_LAYERS.
    # Forward only its entry point to the SDK loader, without changing the decoder.
    shim = folder / "loader.c"
    shim.write_text("""#include <vulkan/vulkan.h>
PFN_vkVoidFunction vk_icdGetInstanceProcAddr(VkInstance i, const char *name) {
    return vkGetInstanceProcAddr(i, name);
}
""")
    for name in (DEC, "libavcodec.63.dylib", "libavutil.61.dylib"):
        shutil.copy2(kit / name, folder / name)
    lib = folder / "libvulkan_intel.dylib"
    subprocess.run(["clang", "-dynamiclib", f"-I{sdk}/include", f"-L{sdk}/lib",
                    f"-Wl,-rpath,{sdk}/lib", shim, "-lvulkan", "-o", lib], check=True)
    subprocess.run(["codesign", "-f", "-s", "-", lib], check=True)
    (folder / "vk_layer_settings.txt").write_text(
        "khronos_validation.validate_sync = true\nkhronos_validation.unique_handles = false\n"
        "khronos_validation.report_flags = error,warn,info\n"
        "khronos_validation.debug_action = VK_DBG_LAYER_ACTION_LOG_MSG\n")
    return dict(VK_ICD_FILENAMES=str(icd), VK_LAYER_PATH=str(sdk / "share/vulkan/validation_only.d"),
                VK_INSTANCE_LAYERS="VK_LAYER_KHRONOS_validation", VK_LAYER_VALIDATE_SYNC="1",
                VK_LAYER_UNIQUE_HANDLES="0", VK_LAYER_SETTINGS_PATH=str(folder), VK_LOADER_DEBUG="layer")


def check(kit, logs, clip, mode, *, bench=False, validation=None, library=None):
    def hashes(flag):
        lines = Path(f"{clip}.{flag}.md5").read_text().splitlines()
        return [line.split()[-1] for line in lines if line.startswith("0,")]

    kind = clip.split("-")[0]
    ref = hashes(1)
    off = ref if kind == "shared" else hashes(0)
    n = len(ref)
    assert n == len(off) == {"shared": 24, "360": 72, "1080": 120, "2160": 120, "toggle": 102}.get(kind, 12)
    changed = sum(a != b for a, b in zip(ref, off))
    assert changed == (0 if kind in ("plain", "shared") else n-12 if kind == "toggle" else n), clip
    if kind == "toggle":
        assert ref[72:84] == off[72:84]
    gpu = mode not in ("cpu", "forced-cpu")
    env = dict(os.environ, NVMTL_PROCESS_ENV="1", NVMTL_NO_INTELXEDEC="1",
               INTELXEDEC_DIRECT="0" if mode == "lavc" else "1",
               INTELXEDEC_COPY_DEFER=str(int("defer" in mode)), INTELXEAV1_FG_GPU=str(int(gpu)))
    env.pop("INTELXEAV1_CPU_COPY", None)
    if mode == "forced-cpu":
        env["INTELXEAV1_CPU_COPY"] = "1"
    env.pop("INTELXEDEC_TRACE", None)
    env.update(validation or {})
    if validation:
        env["INTELXEDEC_TRACE"] = str(logs / f"{clip}.{mode}")
    args = [kit / "vtdec", clip + ".mp4", "10000", "--quiet", "--lib", library or kit / DEC]
    if "async" in mode:
        args.append("--async")
    if not bench:
        args.append("--md5")
    rates, times, packs = [], [], []
    test = "validation" if validation else "perf" if bench else "md5"
    for j in range(3 if bench else 1):
        fn = logs / f"{clip}.{mode}.{test}.{j}.log"
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=120, env=env)
        log = result.stdout
        fn.write_text(log)
        result.check_returncode()
        line = next(line for line in log.splitlines() if line.startswith("DECODER "))
        stats = dict(re.findall(r"(\w+)=([^ ]+)", line))
        assert f"RESULT frames {n} errors 0 samples {n} " in log and int(stats["frames"]) == n, fn
        assert stats["path"] == ("libavcodec" if mode == "lavc" else "direct"), fn
        assert int(stats["fg_gpu"]) == changed*gpu and int(stats["fg_cpu"]) == changed*(not gpu), fn
        assert int(stats["deferred"]) == (n if "defer" in mode else 0), fn
        if not bench:
            out = re.findall(r"md5 ([0-9a-f]{32})", log)
            assert out == ref, (fn, len(out), [i for i, (a, b) in enumerate(zip(out, ref)) if a != b][:5])
            assert sum(a != b for a, b in zip(out, off)) == changed
        if validation:
            assert "Inserted device layer" in log and "  - Synchronization" in log, fn
            assert not re.search(r"Validation (?:Error|Warning)|VUID-|SYNC-HAZARD|Error:", log, re.I), fn
            traces = list(logs.glob(f"{clip}.{mode}.*.txt"))
            assert len(traces) == 1, fn
            copies = [line for line in traces[0].read_text().splitlines() if "gpu_copy_us" in line]
            # Only GPU submissions produce timestamp pairs. Disabling GPU grain
            # alone still sends grainless pictures through the copy engine.
            expected = 0 if mode == "forced-cpu" else n - changed if mode == "cpu" else n
            assert len(copies) == expected, fn
            assert all(float(line.split()[-1]) > float(line.split()[-2]) >= 0 for line in copies), fn
        rates.append(float(stats["fps"]))
        times.append(float(stats["copy_submit_ms"]))
        packs.append(float(stats["fg_pack_us"]))
    print(clip, mode, test, n, f"diff_off={changed}", *map(statistics.median, (rates, times, packs)), flush=True)
    return dict(clip=clip, mode=mode, test=test, n=n, diff_off=changed, fps=rates, submit_ms=times, pack_us=packs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path, help="unpacked kit with a local link to the ANV ICD")
    parser.add_argument("work", type=Path, help="dedicated, disposable clip directory")
    parser.add_argument("--reuse", action="store_true", help="reuse encoded inputs, recompute both references")
    parser.add_argument("--sdk", type=Path, help="Vulkan SDK macOS directory, for validation")
    parser.add_argument("--icd", type=Path, help="ANV ICD JSON, for validation")
    args = parser.parse_args()
    if bool(args.sdk) != bool(args.icd):
        parser.error("--sdk and --icd must be given together")
    kit = args.kit.resolve()
    if args.sdk:
        sdk, icd = args.sdk.resolve(), args.icd.resolve()
    args.work.mkdir(exist_ok=args.reuse)
    os.chdir(args.work)
    logs = Path(tempfile.mkdtemp(dir=".", prefix="results-")).resolve()
    print("Logs", logs, flush=True)
    rows = []
    for d in (8, 10):
        fixtures(d, args.reuse)
        for clip in (f"edge-{d}-4", f"edge-{d}-15", f"limited-{d}"):
            for mode in ("direct", "cpu"):
                rows.append(check(kit, logs, clip, mode))
        for name in ("360", "toggle", "plain"):
            for mode in ("direct", "defer", "async", "defer-async", "lavc", "cpu"):
                rows.append(check(kit, logs, f"{name}-{d}", mode))
        for name in ("1080", "2160"):
            for mode in ("async", "cpu"):
                rows.append(check(kit, logs, f"{name}-{d}", mode))
    if args.sdk:
        with tempfile.TemporaryDirectory(dir=logs) as folder:
            env = validation_kit(kit, sdk, icd, Path(folder))
            for clip in shared_fixtures(args.reuse):
                for mode in ("async", "forced-cpu"):
                    rows.append(check(kit, logs, clip, mode, validation=env, library=Path(folder) / DEC))
            for d in (8, 10):
                for name, mode in (("plain", "async"), ("plain", "lavc"), ("360", "async"), ("toggle", "defer-async"),
                                   ("toggle", "lavc"), ("2160", "async"), ("limited", "forced-cpu"),
                                   ("limited", "cpu"), ("toggle", "cpu"),
                                   ("plain", "forced-cpu"), ("360", "forced-cpu"), ("toggle", "forced-cpu")):
                    rows.append(check(kit, logs, f"{name}-{d}", mode,
                                      validation=env, library=Path(folder) / DEC))
    for name in ("360", "1080", "2160"):
        for d in (8, 10):
            for mode in ("async", "direct"):
                rows.append(check(kit, logs, f"{name}-{d}", mode, bench=True))
    (logs / "summary.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
