"""Check a staged Intel Xe H.264 encoder against Apple software decode and FFmpeg."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile


def check(kit, size, fps, frames, patterns, reorder=True):
    # Explicit registration in this process only. Never let a tuning override
    # mask the shipped GOP defaults or an installed encoder satisfy the test.
    env = {k: v for k, v in os.environ.items() if not k.startswith("INTELXEVENC_")}
    env.update(XEMTL_NO_VIDEOENC="1", XEMTL_NO_VIDEODEC="1", INTELXEVENC_CODECS="h264")
    with tempfile.TemporaryDirectory() as scratch:
        cmd = [kit / "vtencq", "--lib", kit / "libintelxevenc.dylib", "--codec", "h264",
               "--size", size, "--fps", str(fps), "--frames", str(frames), "--decoder", "sw",
               "--patterns", ",".join(patterns), "--dump", scratch]
        if not reorder:
            cmd.append("--noreorder")
        result = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, env=env, timeout=120)
        print(result.stdout, flush=True)
        result.check_returncode()
        if "encoder: io.github.yusufklncc.intelxe.videoencoder.h264 (hardware yes)" not in result.stdout:
            raise RuntimeError("Xe hardware encoder not selected")
        for pattern in patterns:
            # vtencq checks decoded timestamps, duplicates, dimensions and format.
            row = rf"^{pattern}\s+{frames}/{frames}\s+.*\bsw\s+0\s+0\s+"
            if not re.search(row, result.stdout, re.MULTILINE):
                raise RuntimeError(f"{pattern}: incomplete software readback")
            stream = Path(scratch) / f"{pattern}.h264"
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "frame=pict_type",
                                    "-of", "csv=p=0", stream], capture_output=True, text=True,
                                   check=True, timeout=60)
            types = [line.split(",")[0] for line in probe.stdout.splitlines() if line]
            if probe.stderr or len(types) != frames or ("B" in types) != reorder:
                raise RuntimeError(f"{pattern}: unexpected pictures {types}, {probe.stderr}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path, help="unpacked kit with adjacent libvulkan_intel.dylib")
    kit = parser.parse_args().kit.resolve()
    check(kit, "1920x1080", 30, 60, ["gradient", "noise", "text", "scroll"])
    check(kit, "1920x1080", 60, 60, ["scroll"])
    check(kit, "3840x2160", 60, 32, ["scroll"])
    check(kit, "1920x1080", 60, 32, ["scroll"], reorder=False)
    print("H.264 hardware encode, software readback and B-frame checks passed")
