"""Compile trusted source probes. Never load a driver or run GPU work in CI."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from _paths import REPO


def build(out: Path):
    out.mkdir(parents=True, exist_ok=False)
    for name in ("metal_split_readback", "metal_blit_readback", "xemtl_fc_compare"):
        cmd = ["xcrun", "clang", "-arch", "x86_64", "-O2", "-fobjc-arc",
               "-Wall", "-Wextra", "-Werror", str(REPO / "tests" / (name + ".m"))]
        if name.startswith("metal_"):
            cmd.extend(["-framework", "IOKit", "-framework", "Metal"])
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
