"""Test first-use hardware decoding in a fresh process for each group and codec."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

GROUPS = ("cold", "direct", "metal")
CASES = {
    "h264": ("avc1", "avcC", "libx264", "-preset ultrafast"),
    "hevc": ("hvc1", "hvcC", "libx265", "-preset ultrafast -tag:v hvc1 -x265-params pools=2:log-level=error"),
    "main10": ("hvc1", "hvcC", "libx265", "-preset ultrafast -tag:v hvc1 -x265-params pools=2:log-level=error"),
    "av1": ("av01", "av1C", "libaom-av1", "-cpu-used 8"),
    "vp9": ("vp09", "vpcC", "libvpx-vp9", "-deadline realtime -cpu-used 8"),
}


def environment(group):
    env = {k: v for k, v in os.environ.items()
           if k not in ("XEMTL_NO_VIDEODEC", "XEMTL_NO_VIDEOENC", "INTELXE_ANV")
           and not k.startswith(("INTELXEAV1_", "INTELXEDEC_", "INTELXEVENC_"))}
    if group == "direct":
        env.update(XEMTL_NO_VIDEODEC="1", XEMTL_NO_VIDEOENC="1")
    return env


def config_atom(data, atom):
    # Single video track generated here. Skip stsd header/count and VisualSampleEntry.
    start = data.index(b"stsd") + 12
    end = start + int.from_bytes(data[start:start+4], "big")
    pos = start + 86
    while pos + 8 <= end <= len(data):
        size = int.from_bytes(data[pos:pos+4], "big")
        if size <= 8 or pos + size > end:
            break
        if data[pos+4:pos+8] == atom.encode():
            return data[pos+8:pos+size]
        pos += size
    raise ValueError(f"Invalid or absent {atom}")


def fixture(folder, name):
    tag, atom, encoder, options = CASES[name]
    width, height = (1920, 1080) if name in ("h264", "hevc") else (640, 360)
    pix = "yuv420p10le" if name == "main10" else "yuv420p"
    video = folder / (name + ".mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    f"testsrc2=size={width}x{height}:rate=30", "-frames:v", "60", "-threads", "3",
                    "-c:v", encoder, *options.split(), "-pix_fmt", pix, "-movflags", "+faststart",
                    video], check=True, timeout=120)
    info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_packets",
                       "-show_streams", "-of", "json", video], timeout=30))
    stream, = info["streams"]
    if stream["codec_tag_string"] != tag or stream["pix_fmt"] != pix:
        raise ValueError(f"Unexpected {name} input format")
    data = video.read_bytes()
    packets = []
    for packet in info["packets"]:
        pos, size = int(packet["pos"]), int(packet["size"])
        if pos < 0 or size <= 0 or pos + size > len(data):
            raise ValueError("Invalid packet extent")
        packets.append(dict(data=data[pos:pos+size], pts=round(float(packet["pts_time"]) * 30),
                            dts=round(float(packet["dts_time"]) * 30)))
    if sorted(p["pts"] for p in packets) != list(range(60)):
        raise ValueError("Expected 60 distinct presentation times")
    clip = folder / (name + ".plist")
    clip.write_bytes(plistlib.dumps(dict(codec=int.from_bytes(tag.encode(), "big"), width=width,
                     height=height, atom=atom, config=config_atom(data, atom), packets=packets),
                     fmt=plistlib.FMT_BINARY))
    return clip


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("groups", nargs="+", choices=GROUPS)
    parser.add_argument("--kit", type=Path, help="unpacked staged kit, used only by direct")
    args = parser.parse_args()
    if "direct" in args.groups and not args.kit:
        parser.error("direct requires --kit")
    failed = False
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        binary = folder / "vt_first"
        subprocess.run(["clang", "-fobjc-arc", Path(__file__).with_name("vt_first.m"),
                        "-framework", "VideoToolbox", "-framework", "CoreMedia", "-framework",
                        "CoreVideo", "-framework", "Foundation", "-o", binary], check=True)
        clips = {name: fixture(folder, name) for name in CASES}
        for group in args.groups:
            passed = 0
            for name, clip in clips.items():
                library = args.kit.resolve() / "libintelxeav1dec.dylib" if group == "direct" else "-"
                result = subprocess.run([binary, group, clip, library], env=environment(group),
                                        text=True, capture_output=True, timeout=60)
                line = result.stdout.strip()
                print(group, name, f"rc={result.returncode}", line, result.stderr.strip(), flush=True)
                if result.returncode == 0 and line == "hw=1 frames=60/60 unique=60 error=0":
                    passed += 1
                elif not (group == "cold" and result.returncode == 1 and line == "create=-12906"):
                    failed = True
            print(group, f"{passed}/{len(clips)} hardware sessions", flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
