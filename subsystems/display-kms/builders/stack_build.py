#!/usr/bin/env python3
"""Manifest-driven builders for the active XeGfx 0.0.44 stack and XeMTLDriver.

The scripts in subsystems/display-kms/builders/scripts/ are the ones that built the running kexts; this driver is the
piece that makes them reproducible: it resolves every patch from platform/manifest.json (no hard-coded
revision or patch order), applies the stack to a prepared source tree, runs the vendored scripts,
and verifies the result with the Issue #46 firmware gate.

  python3 subsystems/display-kms/builders/stack_build.py check
  python3 subsystems/display-kms/builders/stack_build.py check-fw
  python3 subsystems/display-kms/builders/stack_build.py build-core --src TREE --out OUT
  python3 subsystems/display-kms/builders/stack_build.py build-xemtl --src TREE --out OUT [--vulkan-headers INC]
  python3 subsystems/display-kms/builders/stack_build.py verify-kext OUT/XeGfx.kext

The source trees are not vendored (they are upstream checkouts pinned by platform/manifest.json):
  core  = WTLNvidiaGfx @ rev pinned under upstreams.wtl_nvidia_gfx_core, with deps/xe-src
          (linux, freebsd, drm-kmod) and linux-firmware available; set XEGFX_FW.
  xemtl = WTLNvidiaGfx @ upstreams.wtl_nvidia_gfx_plugin with ArrowWhatever patches applied.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
MANIFEST = REPO / "platform" / "manifest.json"
SCRIPTS = HERE / "scripts"

# kms_drm patches target drivers/gpu/drm/i915/** and belong to the drm-kmod subtree, not the
# WTLNvidiaGfx main tree; applying them to the wrong tree always fails.
CORE_WTL_GROUPS = ["kms_core"]
DRM_GROUPS = ["kms_drm"]
CORE_GROUPS = [*CORE_WTL_GROUPS, *DRM_GROUPS]  # everything build-core needs
XEMTL_GROUPS = ["kms_plugin"]

# A slice may carry paths for several trees (board identity: core+plugin; boot handoff: core+drm+bootguard).
# `git apply --include` routes each tree without splitting the patch file again.
CORE_INCLUDES = ("gpu/**", "kexts/**", "tools/**", "flmh_board_mtl.h")
DRM_INCLUDES = ("drivers/**",)
PLUGIN_INCLUDES = ("plugin/**",)

# Vendored script -> path inside the core source tree (they resolve ../.. themselves).
SCRIPT_INSTALL = {
    "build_xegfx.sh": "build/nvgfx/build_xegfx.sh",
    "link.sh": "gpu/xegfx/tools/link.sh",
    "build-xegfxdisplay.sh": "tools/build-xegfxdisplay.sh",
    "build_nvaccel.sh": "build/nvgfx/build_nvaccel.sh",
    "kext_flags.sh": "build/nvgfx/kext_flags.sh",
    "build_xegfxagdc.sh": "build/nvgfx/build_xegfxagdc.sh",
    "build_xegfxintelfb.sh": "build/nvgfx/build_xegfxintelfb.sh",
}


def load_manifest(path: pathlib.Path = MANIFEST) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def patch_files(manifest: dict, groups: list[str], root: pathlib.Path = REPO) -> list[str]:
    """Ordered patch list for the given manifest groups; every file must exist."""
    out = []
    for g in groups:
        if g not in manifest.get("patches", {}):
            raise SystemExit(f"manifest has no patch group {g!r}")
        out.extend(manifest["patches"][g])
    missing = [p for p in out if not (root / p).is_file()]
    if missing:
        raise SystemExit("missing patch file(s): " + ", ".join(missing))
    return out


def script_check(scripts: pathlib.Path = SCRIPTS) -> list[str]:
    """`bash -n` every vendored script (pure syntax, no macOS toolchain needed)."""
    problems = []
    for sh in sorted(scripts.glob("*.sh")):
        p = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
        if p.returncode != 0:
            problems.append(f"{sh.name}: {p.stderr.strip().splitlines()[0] if p.stderr.strip() else 'syntax error'}")
    return problems


def cmd_check(args) -> int:
    manifest = load_manifest()
    problems = []
    for groups in (CORE_WTL_GROUPS, DRM_GROUPS, XEMTL_GROUPS):
        try:
            patches = patch_files(manifest, groups)
        except SystemExit as e:
            problems.append(str(e))
            continue
        print(f"  {len(patches)} patch(es) in {', '.join(groups)}")
    slices = manifest.get("patch_slices", [])
    if len(slices) != 9:
        problems.append(f"manifest declares {len(slices)} patch slices, expected 9 orthogonal slices")
    seen: set[str] = set()
    for sl in slices:
        sid = sl.get("id", "?")
        files = sl.get("files", [])
        if not files:
            problems.append(f"slice {sid}: no files")
        for rel in files:
            if not (REPO / rel).is_file():
                problems.append(f"slice {sid}: missing file {rel}")
            if rel in seen:
                problems.append(f"slice {sid}: duplicate file {rel}")
            seen.add(rel)
        for route in sl.get("routes", []):
            if route not in manifest.get("patches", {}):
                problems.append(f"slice {sid}: route {route!r} is not a manifest patch group")
    declared = {p for files in manifest.get("patches", {}).values() for p in files}
    if seen - declared:
        problems.append("slice file(s) not routed to a patch group: " + ", ".join(sorted(seen - declared)))
    print(f"  {len(slices)} orthogonal patch slice(s) cover {len(seen)} file(s)")
    problems.extend(script_check())
    for name in SCRIPT_INSTALL:
        if not (SCRIPTS / name).is_file():
            problems.append(f"missing vendored script {name}")
    # XEGFX_FW is mandatory for a build, but `check` may run on a tree without firmware.
    import os
    if os.environ.get("XEGFX_FW"):
        p = subprocess.run([sys.executable, str(HERE / "xegfx_fw_gate.py"), "check-fw"], capture_output=True, text=True)
        print("  " + (p.stdout or p.stderr).strip())
        if p.returncode != 0:
            problems.append("XEGFX_FW gate failed")
    else:
        print("  note: XEGFX_FW not set (build will refuse to run without it)")
    if problems:
        for p in problems:
            print(f"FAIL: {p}", file=sys.stderr)
        return 1
    print("PASS: manifest patch stack, vendored scripts and firmware gate are consistent")
    return 0


def _install_scripts(src: pathlib.Path) -> None:
    for name, rel in SCRIPT_INSTALL.items():
        dst = src / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((SCRIPTS / name).read_bytes())
        dst.chmod(0o755)


def _apply(src: pathlib.Path, patches: list[str], includes: tuple[str, ...] = ()) -> None:
    inc = [f"--include={i}" for i in includes]
    for rel in patches:
        check = subprocess.run(["git", "-C", str(src), "apply", "--check", *inc, str(REPO / rel)],
                               capture_output=True, text=True)
        if check.returncode != 0:
            raise SystemExit(f"patch does not apply: {rel}\n{check.stderr.strip()[:400]}")
        subprocess.run(["git", "-C", str(src), "apply", *inc, str(REPO / rel)], check=True)
        print(f"  applied {rel}")


def cmd_build_core(args) -> int:
    import os
    src, out = args.src.resolve(), args.out.resolve()
    if not (src / "gpu/xegfx").is_dir():
        raise SystemExit(f"not a core source tree: {src}")
    drm = (args.drm_src or (src / "deps/xe-src/drm-kmod")).resolve()
    if not drm.is_dir():
        raise SystemExit(f"drm-kmod source tree not found: {drm} (pass --drm-src)")
    if not os.environ.get("XEGFX_FW"):
        raise SystemExit("XEGFX_FW is mandatory for build-core (Issue #46)")
    subprocess.run([sys.executable, str(HERE / "xegfx_fw_gate.py"), "check-fw"], check=True)
    manifest = load_manifest()
    _apply(src, patch_files(manifest, CORE_WTL_GROUPS), CORE_INCLUDES)
    _apply(drm, patch_files(manifest, DRM_GROUPS), DRM_INCLUDES)
    _install_scripts(src)
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "FLMH_REPO_ROOT": str(REPO), "OUTROOT": str(out)}
    steps = [
        ["bash", str(src / "build/nvgfx/build_xegfx.sh")],
        ["bash", str(src / "tools/build-xegfxdisplay.sh")],
        ["bash", str(src / "build/nvgfx/build_nvaccel.sh"), "xegfxaccel"],
        ["bash", str(src / "build/nvgfx/build_xegfxagdc.sh")],
        ["bash", str(src / "build/nvgfx/build_xegfxintelfb.sh")],
    ]
    for cmd in steps:
        print("+", " ".join(cmd))
        subprocess.run(cmd, cwd=str(src), env=env, check=True)
    # Collect the five kexts into OUT/ so the stage directory is self-contained.
    artifacts = {
        "XeGfx.kext": src / "gpu/xegfx/out/XeGfx.kext",
        "XeGfxDisplay.kext": src / "nvrmfb-adapter/kexts/XeGfxDisplay/out/XeGfxDisplay.kext",
        "XeGfxAccel.kext": out / "XeGfxAccel/26/XeGfxAccel.kext",
        "XeGfxAGDC.kext": out / "XeGfxAGDC/XeGfxAGDC.kext",
        "XeGfxIntelFB.kext": out / "XeGfxIntelFB/XeGfxIntelFB.kext",
    }
    missing = [name for name, path in artifacts.items() if not path.is_dir()]
    if missing:
        raise SystemExit("STOP: build did not produce " + ", ".join(missing))
    for name, path in artifacts.items():
        dest = out / name
        if path.resolve() != dest.resolve():
            shutil.copytree(path, dest, dirs_exist_ok=True)
    subprocess.run([sys.executable, str(HERE / "xegfx_fw_gate.py"), "verify-kext", str(out / "XeGfx.kext")], check=True)
    print(f"PASS: 5 kexts collected into {out} (XeGfx gate passed)")
    return 0


def cmd_build_xemtl(args) -> int:
    import os
    src, out = args.src.resolve(), args.out.resolve()
    plugin = src / "plugin"
    if not (plugin / "XeMTLDevice.m").is_file():
        raise SystemExit(f"no plugin/XeMTLDevice.m in {src}")
    _apply(src, patch_files(load_manifest(), XEMTL_GROUPS), PLUGIN_INCLUDES)
    out.mkdir(parents=True, exist_ok=True)
    dest = out / "XeMTLDriver"
    inc = args.vulkan_headers or os.environ.get("XEGFX_VULKAN_HEADERS") or str(src / "deps/Vulkan-Headers/include")
    cmd = ["xcrun", "clang", "-arch", "x86_64", "-bundle", "-fobjc-arc", "-O2",
           "-Wno-protocol", "-Wno-incomplete-implementation", "-mmacosx-version-min=15.0",
           f"-I{inc}", "-o", str(dest), "XeMTLDevice.m",
           "-framework", "Foundation", "-framework", "Metal", "-framework", "IOSurface",
           "-framework", "IOKit", "-framework", "CoreFoundation"]
    subprocess.run(cmd, cwd=str(plugin), check=True)
    # Search the raw Mach-O bytes: /usr/bin/strings on Tahoe skips the LINKEDIT symbol table, where these
    # names live, so its output is toolchain-dependent. A byte search is the same check on every machine.
    blob = dest.read_bytes()
    for needle in ("XeMTLDevice", "nvmtl_snap"):
        if needle.encode() not in blob:
            raise SystemExit(f"XeMTLDriver verification failed: {needle} not found")
    print(f"PASS: XeMTLDriver built at {dest}")
    return 0


def cmd_verify(args) -> int:
    return subprocess.run([sys.executable, str(HERE / "xegfx_fw_gate.py"), "verify-kext",
                           str(args.kext)]).returncode


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("check-fw")
    for name in ("build-core", "build-xemtl"):
        p = sub.add_parser(name)
        p.add_argument("--src", type=pathlib.Path, required=True)
        p.add_argument("--out", type=pathlib.Path, required=True)
        if name == "build-core":
            p.add_argument("--drm-src", type=pathlib.Path,
                           help="drm-kmod tree for kms_drm patches (default: SRC/deps/xe-src/drm-kmod)")
        if name == "build-xemtl":
            p.add_argument("--vulkan-headers", help="Vulkan-Headers include directory")
    p_v = sub.add_parser("verify-kext")
    p_v.add_argument("kext", type=pathlib.Path)
    args = ap.parse_args(argv)

    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "check-fw":
        return subprocess.run([sys.executable, str(HERE / "xegfx_fw_gate.py"), "check-fw"]).returncode
    if args.cmd == "build-core":
        return cmd_build_core(args)
    if args.cmd == "build-xemtl":
        return cmd_build_xemtl(args)
    return cmd_verify(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
