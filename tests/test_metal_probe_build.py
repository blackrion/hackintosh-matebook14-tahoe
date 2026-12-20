"""Compile trusted source probes. Never load a driver or run GPU work in CI."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from _paths import REPO


def build(out: Path):
    out.mkdir(parents=True, exist_ok=False)
    extra_frameworks = {
        "metal_async_compile": ("IOKit", "Metal"),
        "vt_pixel_transfer": ("VideoToolbox", "CoreVideo", "Metal"),
        "metal_split_readback": ("IOKit", "Metal"),
        "metal_blit_readback": ("IOKit", "Metal"),
        "metal_gpu_params": ("IOKit", "Metal"),
        "metal_native_contract": ("IOKit", "Metal", "MetalPerformanceShaders", "Vision",
                                  "CoreML", "CoreGraphics", "CoreText"),
        "coreaudio_realtime_probe": ("AudioToolbox", "CoreAudio"),
    }
    for name in ("metal_async_compile", "metal_split_readback", "metal_blit_readback", "xemtl_fc_compare",
                 "metal_native_contract", "coreaudio_realtime_probe", "vt_pixel_transfer", "metal_gpu_params"):
        cmd = ["xcrun", "clang", "-arch", "x86_64", "-O2", "-fobjc-arc",
               "-Wall", "-Wextra", "-Werror", str(REPO / "tests" / (name + ".m"))]
        for fw in extra_frameworks.get(name, ()):
            cmd.extend(["-framework", fw])
        cmd.extend(["-framework", "Foundation", "-o", str(out / name)])
        subprocess.run(cmd, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="keep probes in a new directory")
    args = parser.parse_args()
    if args.out:
        build(args.out)
    else:
        with tempfile.TemporaryDirectory() as temp:
            build(Path(temp) / "bin")
