#!/usr/bin/env python3
"""
Build NMTrust.kext (v1.0.0 from nullmoth/nvidia-macos-driver v3.3) reproducibly
for HUAWEI MateBook 14 2024 (FLMH-XX-PCB, macOS 26 Tahoe).

Upstream license for NMTrust.kext: PolyForm Noncommercial License 1.0.0
  https://polyformproject.org/licenses/noncommercial/1.0.0
Required Notice: Copyright (c) 2026 NullMoth Systems (https://nullmothsystems.com)
See licenses/POLYFORM-NONCOMMERCIAL-1.0.0.txt.

Inputs (all pinned by exact commit SHA or archive SHA-256):
- nullmoth/nvidia-macos-driver @ 8e5351e1367fa00663312415f3a371cf7aebfa05 (v3.3)
- acidanthera/MacKernelSDK @ 3f750085caa17ec3a7880f11c11bf4f48cd6a164 (BSD-3)
- dortania/build-repo Lilu-1.7.3-DEBUG.zip (BSD-3, SDK headers/plugin_start.cpp)
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import urllib.request

_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _ci_lib import (
    codesign_bundle,
    git_shallow_clone,
    macho_uuid,
    manifest_upstream,
    nm_undef_symbols,
    run,
    sha256_file,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

SCRIPT_DIR = Path(__file__).resolve().parent
WORK = SCRIPT_DIR / "build_nmtrust"
DIST = SCRIPT_DIR / "dist"

NULLMOTH_REPO, NULLMOTH_COMMIT = manifest_upstream("nullmoth_nmtrust")
MACKERNELSDK_REPO, MACKERNELSDK_COMMIT = manifest_upstream("mackernelsdk_nmtrust")
LILU_DEBUG_URL = "https://github.com/dortania/build-repo/releases/download/Lilu-0515f40/Lilu-1.7.3-DEBUG.zip"
LILU_DEBUG_SHA256 = "d7223d5084c00f73b836f37350b1e606a0061fe03f00af955b97339326b2d9af"
NMTRUST_VER = "1.0.0"


def fetch_verified_lilu_debug(dest_dir: Path, local_zip: Path | None = None) -> Path:
    """Download (or copy local) Lilu DEBUG archive, verify SHA-256, and unpack Lilu.kext."""
    zip_path = dest_dir / "Lilu-1.7.3-DEBUG.zip"
    if local_zip is not None and local_zip.is_file():
        shutil.copy2(local_zip, zip_path)
    else:
        print(f"+ fetch {LILU_DEBUG_URL} -> {zip_path}", flush=True)
        req = urllib.request.Request(LILU_DEBUG_URL, headers={"User-Agent": "flmh-nmtrust-builder/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as out_f:
            shutil.copyfileobj(resp, out_f)
    got = sha256_file(zip_path)
    if got != LILU_DEBUG_SHA256:
        raise RuntimeError(f"Lilu DEBUG zip SHA-256 mismatch: got {got}, expected {LILU_DEBUG_SHA256}")
    unpack_dir = dest_dir / "lilu-debug"
    if unpack_dir.exists():
        shutil.rmtree(unpack_dir)
    unpack_dir.mkdir(parents=True, exist_ok=True)
    run(["ditto", "-x", "-k", str(zip_path), str(unpack_dir)])
    lilu_kext = unpack_dir / "Lilu.kext"
    sdk_hdr = lilu_kext / "Contents" / "Resources" / "Headers" / "plugin_start.hpp"
    if not sdk_hdr.is_file():
        raise RuntimeError(f"Unpacked Lilu DEBUG missing SDK header: {sdk_hdr}")
    return lilu_kext


def verify_nmtrust_kext(kext_path: Path) -> dict:
    """Verify Info.plist, Mach-O architecture/type, Lilu dependency, and exported/undefined symbols."""
    plist_path = kext_path / "Contents" / "Info.plist"
    bin_path = kext_path / "Contents" / "MacOS" / "NMTrust"
    if not plist_path.is_file():
        raise RuntimeError(f"Missing Info.plist: {plist_path}")
    if not bin_path.is_file() or bin_path.stat().st_size == 0:
        raise RuntimeError(f"Missing NMTrust Mach-O binary: {bin_path}")

    run(["plutil", "-lint", str(plist_path)])
    info = plistlib.loads(plist_path.read_bytes())
    bundle_id = info.get("CFBundleIdentifier")
    if bundle_id != "com.nullmoth.NMTrust":
        raise RuntimeError(f"Unexpected CFBundleIdentifier: {bundle_id!r}")
    libs = info.get("OSBundleLibraries") or {}
    if "as.vit9696.Lilu" not in libs:
        raise RuntimeError(f"NMTrust Info.plist missing as.vit9696.Lilu in OSBundleLibraries: {libs!r}")

    hv = subprocess.check_output(["otool", "-hv", str(bin_path)], text=True)
    if "X86_64" not in hv or "KEXTBUNDLE" not in hv:
        raise RuntimeError(f"Unexpected Mach-O header for NMTrust:\n{hv}")

    undef = nm_undef_symbols(bin_path)
    defined_out = subprocess.check_output(["xcrun", "nm", "-g", "-U", str(bin_path)], text=True)
    if "_kmod_info" not in defined_out:
        raise RuntimeError("NMTrust binary missing defined _kmod_info symbol")

    return {
        "bundleIdentifier": bundle_id,
        "version": str(info.get("CFBundleShortVersionString", "")),
        "osBundleLibraries": sorted(libs.keys()),
        "binarySizeBytes": bin_path.stat().st_size,
        "binarySha256": sha256_file(bin_path),
        "machoUuid": macho_uuid(bin_path),
        "undefSymbolCount": len(undef),
        "undefSymbols": undef,
    }


def stage_outputs(kext_path: Path, report_path: Path, stage_dir: Path) -> Path:
    """Copy verified NMTrust.kext + report + SHA256SUMS into stage_dir."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    dst_kext = stage_dir / "NMTrust.kext"
    if dst_kext.exists():
        shutil.rmtree(dst_kext)
    shutil.copytree(kext_path, dst_kext, symlinks=True)
    dst_report = stage_dir / report_path.name
    shutil.copy2(report_path, dst_report)

    sums_lines = []
    for f in sorted(p for p in dst_kext.rglob("*") if p.is_file()):
        rel = f.relative_to(stage_dir).as_posix()
        sums_lines.append(f"{sha256_file(f)}  {rel}")
    sums_lines.append(f"{sha256_file(dst_report)}  {dst_report.name}")
    sums_path = stage_dir / "SHA256SUMS"
    sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    return sums_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build NMTrust.kext reproducibly from pinned NullMoth v3.3")
    ap.add_argument("--lilu-zip", type=Path, default=None, help="Optional local Lilu-1.7.3-DEBUG.zip path")
    ap.add_argument("--stage-dir", type=Path, default=None, help="Optional external staging directory for NMTrust.kext + SHA256SUMS")
    ap.add_argument("--keep-work", action="store_true", help="Keep intermediate build directory")
    args = ap.parse_args(argv)

    local_lilu = args.lilu_zip or (Path(os.environ["FLMH_LILU_DEBUG_ZIP"]) if "FLMH_LILU_DEBUG_ZIP" in os.environ else None)

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    nm_dir = WORK / "nvidia-macos-driver"
    mks_dir = WORK / "MacKernelSDK"
    out_dir = WORK / "out"
    out_dir.mkdir(parents=True, exist_ok=True)

    nm_sha = git_shallow_clone(
        nm_dir,
        NULLMOTH_REPO,
        NULLMOTH_COMMIT,
        sparse_paths=["kexts/NMTrust", "kexts/NMTrustList", "build", "LICENSE"],
    )
    mks_sha = git_shallow_clone(mks_dir, MACKERNELSDK_REPO, MACKERNELSDK_COMMIT)
    lilu_kext = fetch_verified_lilu_debug(WORK, local_zip=local_lilu)

    run(["bash", str(nm_dir / "kexts" / "NMTrust" / "build.sh"), str(lilu_kext), str(mks_dir), str(out_dir)])
    built_kext = out_dir / "NMTrust.kext"
    codesign_bundle(built_kext)
    meta = verify_nmtrust_kext(built_kext)

    zip_path = DIST / f"NMTrust-{NMTRUST_VER}-flmh.zip"
    zip_sha = zip_and_sha256(Path("NMTrust.kext"), zip_path, cwd=out_dir)

    report = {
        "component": "NMTrust.kext",
        "license": "PolyForm-Noncommercial-1.0.0",
        "requiredNotice": "Copyright (c) 2026 NullMoth Systems (https://nullmothsystems.com)",
        "upstream": {
            "nullmothRepo": NULLMOTH_REPO,
            "nullmothCommit": nm_sha,
            "macKernelSdkRepo": MACKERNELSDK_REPO,
            "macKernelSdkCommit": mks_sha,
            "liluDebugUrl": LILU_DEBUG_URL,
            "liluDebugSha256": LILU_DEBUG_SHA256,
        },
        "toolchain": toolchain_info(),
        "kext": meta,
        "artifact": {
            "zip": zip_path.name,
            "zipSha256": zip_sha,
        },
    }
    report_path = DIST / "NMTRUST-REPORT.json"
    write_report(report_path, report, banner="=== NMTrust.kext Build Report ===")

    if args.stage_dir is not None:
        sums_path = stage_outputs(built_kext, report_path, args.stage_dir.resolve())
        print(f"Staged NMTrust.kext + {sums_path.name} -> {args.stage_dir.resolve()}", flush=True)

    if not args.keep_work:
        shutil.rmtree(WORK)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
