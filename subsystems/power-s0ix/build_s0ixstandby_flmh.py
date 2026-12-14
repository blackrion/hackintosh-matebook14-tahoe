#!/usr/bin/env python3
"""
Build the FLMH-patched S0ixStandby.kext (0.10.0-flmh) reproducibly for HUAWEI MateBook 14 2024
(FLMH-XX-PCB, Core Ultra 5 125H / Meteor Lake 0xAA, macOS 26 Tahoe).

Upstream license: BSD-3-Clause (labrouss/S0ixStandby).

Inputs (all pinned by exact commit SHA in platform/manifest.json):
- labrouss/S0ixStandby @ upstreams.s0ixstandby (v0.10.0, adds -s0ixtpmidle firmware TPM CRB idle)
- acidanthera/MacKernelSDK @ upstreams.mackernelsdk_s0ix
- patches.s0ix (subsystems/power-s0ix/patch/s0ix-mtl-flmh.patch: SimpleHDA D3 guard, -s0ixl12noclkpm, MTL PMC LTR map)

Stock and earlier FLMH builds share the version. Require the FLMH and SN740 D0 markers.
"""
from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _ci_lib import (
    apply_patch_series,
    codesign_bundle,
    git_shallow_clone,
    macho_uuid,
    manifest_patches,
    manifest_upstream,
    nm_undef_symbols,
    run,
    sha256_file,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

SCRIPT_DIR = Path(__file__).resolve().parent
WORK = SCRIPT_DIR / "build_s0ixstandby"
DIST = SCRIPT_DIR / "dist"

S0IX_REPO, S0IX_COMMIT = manifest_upstream("s0ixstandby")
MACKERNELSDK_REPO, MACKERNELSDK_COMMIT = manifest_upstream("mackernelsdk_s0ix")
S0IX_PATCHES = manifest_patches("s0ix")
S0IX_VER = "0.10.0"
LAB_STAGE = DIST / f"{S0IX_VER}-flmh-d0"
BUNDLE_ID = "com.labrouss.S0ixStandby"
FLMH_MARKER = b"s0ixl12noclkpm"
TPM_MARKER = b"s0ixtpmidle"
D0_MARKER = b"SN740 D0 pre-notify"


def verify_s0ix_kext(kext_path: Path) -> dict:
    """Verify Info.plist, Mach-O type, the FLMH marker and the kmod entry point."""
    plist_path = kext_path / "Contents" / "Info.plist"
    bin_path = kext_path / "Contents" / "MacOS" / "S0ixStandby"
    if not plist_path.is_file():
        raise RuntimeError(f"Missing Info.plist: {plist_path}")
    if not bin_path.is_file() or bin_path.stat().st_size == 0:
        raise RuntimeError(f"Missing S0ixStandby Mach-O binary: {bin_path}")

    run(["plutil", "-lint", str(plist_path)])
    info = plistlib.loads(plist_path.read_bytes())
    if info.get("CFBundleIdentifier") != BUNDLE_ID:
        raise RuntimeError(f"Unexpected CFBundleIdentifier: {info.get('CFBundleIdentifier')!r}")
    if str(info.get("CFBundleVersion", "")) != S0IX_VER:
        raise RuntimeError(f"Unexpected CFBundleVersion: {info.get('CFBundleVersion')!r} (want {S0IX_VER})")

    hv = subprocess.check_output(["otool", "-hv", str(bin_path)], text=True)
    if "X86_64" not in hv or "KEXTBUNDLE" not in hv:
        raise RuntimeError(f"Unexpected Mach-O header for S0ixStandby:\n{hv}")
    raw = bin_path.read_bytes()
    if FLMH_MARKER not in raw:
        raise RuntimeError(f"Built binary lacks the FLMH marker {FLMH_MARKER!r}: patch not applied?")
    if D0_MARKER not in raw:
        raise RuntimeError(f"Built binary lacks the SN740 timing marker {D0_MARKER!r}")
    if TPM_MARKER not in raw:
        raise RuntimeError(f"Built binary lacks the 0.10.0 TPM marker {TPM_MARKER!r}: wrong upstream version?")
    defined_out = subprocess.check_output(["xcrun", "nm", "-g", "-U", str(bin_path)], text=True)
    if "_kmod_info" not in defined_out:
        raise RuntimeError("S0ixStandby binary missing defined _kmod_info symbol")

    undef = nm_undef_symbols(bin_path)
    return {
        "bundleIdentifier": BUNDLE_ID,
        "version": str(info.get("CFBundleShortVersionString", "")),
        "flmhMarker": FLMH_MARKER.decode(),
        "d0Marker": D0_MARKER.decode(),
        "binarySizeBytes": bin_path.stat().st_size,
        "binarySha256": sha256_file(bin_path),
        "machoUuid": macho_uuid(bin_path),
        "undefSymbolCount": len(undef),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build FLMH S0ixStandby.kext reproducibly from pinned labrouss/S0ixStandby")
    ap.add_argument("--stage-dir", type=Path, default=LAB_STAGE,
                    help=f"Signed bundle directory (default: lab-s0ix source dist/{LAB_STAGE.name})")
    ap.add_argument("--keep-work", action="store_true", help="Keep intermediate build directory")
    args = ap.parse_args(argv)

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    src = WORK / "S0ixStandby"
    s0ix_sha = git_shallow_clone(src, S0IX_REPO, S0IX_COMMIT)
    mks_sha = git_shallow_clone(src / "MacKernelSDK", MACKERNELSDK_REPO, MACKERNELSDK_COMMIT)
    apply_patch_series(src, S0IX_PATCHES, use_git=True)

    run(["make", "-C", str(src)])
    built_kext = src / "build" / "Release" / "S0ixStandby.kext"
    meta = verify_s0ix_kext(built_kext)   # unsigned binary hash: comparable across rebuilds
    codesign_bundle(built_kext)
    meta["signedBinarySha256"] = sha256_file(built_kext / "Contents/MacOS/S0ixStandby")

    out_dir = WORK / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(built_kext, out_dir / "S0ixStandby.kext", symlinks=True)
    zip_path = DIST / f"S0ixStandby-{S0IX_VER}-flmh.zip"
    zip_sha = zip_and_sha256(Path("S0ixStandby.kext"), zip_path, cwd=out_dir)

    report = {
        "component": "S0ixStandby.kext",
        "license": "BSD-3-Clause",
        "upstream": {
            "s0ixRepo": S0IX_REPO,
            "s0ixCommit": s0ix_sha,
            "macKernelSdkRepo": MACKERNELSDK_REPO,
            "macKernelSdkCommit": mks_sha,
            "patches": [p.name for p in S0IX_PATCHES],
        },
        "toolchain": toolchain_info(),
        "kext": meta,
        "artifact": {"zip": zip_path.name, "zipSha256": zip_sha},
    }
    write_report(DIST / "S0IXSTANDBY-REPORT.json", report, banner="=== S0ixStandby.kext Build Report ===")

    dst = args.stage_dir.resolve() / "S0ixStandby.kext"
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(out_dir / "S0ixStandby.kext", dst, symlinks=True)
    print(f"Staged S0ixStandby.kext -> {dst}", flush=True)

    if not args.keep_work:
        shutil.rmtree(WORK)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
