"""Select CI builds using the same scripts, upstream pins and patch lists as the builders."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from _ci_lib import load_manifest, MANIFEST_PATH, REPO_ROOT

# Manifest builder, timeout in minutes, artifact name, files under dist/.
BUILDS = {
    "wifi": ("wifi_ax201", 25, "AirportItlwm-Tahoe-FLMH-AX201",
             "AirportItlwm-Tahoe-FLMH-AX201.zip BUILD-REPORT.json"),
    "touchpad": ("touchpad_voodooi2c", 20, "VoodooI2C-FLMH-Tahoe",
                 "VoodooI2C-FLMH-Tahoe.zip VOODOOI2C-REPORT.json VOODOOGPIO-MTL-REPORT.json"),
    "libdrm": ("libdrm", 15, "libdrm-FLMH-XGDR", "libdrm-flmh-xgdr.zip LIBDRM-REPORT.json"),
    "mesa": ("mesa_anv", 45, "Mesa-ANV-FLMH-ZeroWeak", "libvulkan_intel-flmh-zero-weak.zip MESA-ANV-REPORT.json"),
    "videotoolbox": ("videotoolbox", 30, "IntelXe-VideoToolbox-FLMH",
                     "IntelXe-VideoToolbox-FLMH.zip VIDEOTOOLBOX-REPORT.json"),
}
SHARED = {".github/workflows/lint-and-test.yml", "platform/tools/_ci_lib.py", "platform/tools/ci_builds.py"}


def inputs(manifest, key):
    meta = manifest["components"]["active_builders"][key]
    script = meta["script"]
    upstreams = manifest["upstreams"]
    declared = meta.get("upstreams")
    if isinstance(declared, list):
        pins = {name: (upstreams[name].get("url"), upstreams[name]["rev"])
                for name in declared if name in upstreams}
    else:
        pins = {name: (up.get("url"), up["rev"]) for name, up in upstreams.items()
                if any(pin["file"] == script for pin in up.get("builder_pins", []))}
    group = "touchpad" if key == "touchpad_voodooi2c" else key
    return script, pins, manifest["patches"].get(group, [])


def affected(before, after, changed):
    if changed & SHARED:
        return list(BUILDS)
    selected = []
    for name, (key, *_) in BUILDS.items():
        current = inputs(after, key)
        script, _, patches = current
        # Mesa and libdrm share a directory but have independent scripts and patches.
        own_dir = str(Path(script).parent) + "/"
        extra = name in ("wifi", "touchpad") and any(
            p.startswith(own_dir) and not p.endswith(".md") for p in changed
        )
        if current != inputs(before, key) or script in changed or changed.intersection(patches) or extra:
            selected.append(name)
    return selected


def select(choice, base, manifest):
    if choice == "tests":
        return []
    if choice in BUILDS:
        return [choice]
    if choice not in ("auto", "all"):
        raise ValueError(f"Unknown component: {choice}")
    if choice == "all" or not base or not base.strip("0"):
        return list(BUILDS)
    # Compare the PR merge tree to its base, or the pushed tree to its previous tip.
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=REPO_ROOT, text=True)

    try:
        changed = set(git("diff", "--name-only", "--no-renames", "-z", base, "HEAD").split("\0"))
        before = json.loads(git("show", f"{base}:{MANIFEST_PATH.relative_to(REPO_ROOT)}"))
        return affected(before, manifest, changed)
    except (subprocess.CalledProcessError, KeyError, ValueError) as exc:
        print(f"Cannot compare base, building all components: {exc}", file=sys.stderr)
        return list(BUILDS)


def matrix(manifest, selected):
    jobs = []
    for name in selected:
        key, timeout, artifact, files = BUILDS[name]
        script = Path(manifest["components"]["active_builders"][key]["script"])
        jobs.append(dict(name=name, timeout=timeout, artifact=artifact, files=files,
                         directory=str(script.parent), script=script.name))
    return jobs


if __name__ == "__main__":
    manifest = load_manifest()
    selected = select(sys.argv[1], sys.argv[2], manifest)
    jobs = matrix(manifest, selected)
    summary = "Driver builds: " + (", ".join(selected) or "none")
    print(summary)
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print("components=" + json.dumps(jobs), file=out)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(summary, file=out)
