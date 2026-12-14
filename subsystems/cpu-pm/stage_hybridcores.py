#!/usr/bin/env python3
"""Stage and verify IntelHybridCores v0.5.1 into subsystems/cpu-pm/dist/ for the lab-hybridcores USB slot.

Verifies the upstream release archive SHA-256, extracts IntelHybridCores.kext into the gitignored
subsystems/cpu-pm/dist/ directory, and enforces bundle ID, version, IOPCIFamily/Lilu dependencies,
Mach-O x86_64 KEXTBUNDLE type, feature markers (hc_selftest / hcboost / hcresolve), and codesign.
Never writes to OC_ESP or /Library/Extensions.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _ci_lib import macho_uuid, run, sha256_file, write_report  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
WORKSPACE_ROOT = Path(os.environ.get("HACKINTOSH_ROOT") or REPO_ROOT.parent).resolve()
TARGET_VER = "0.5.1"
DIST = SCRIPT_DIR / "dist" / TARGET_VER
BUNDLE_ID = "io.github.rodgod-rr.IntelHybridCores"
ARCHIVE_NAME = "IntelHybridCores-0.5.1-macOS-26.7.3-25G342.zip"
EXPECTED_ZIP_SHA256 = "00acf4a3d04849c5f9ef8a9db6c6bccc6b670b030a3fa905d0d3604b197d4a95"
REQUIRED_MARKERS = (b"hc_selftest", b"hcboost", b"hc_boost", b"hcresolve")
REQUIRED_LIBS = ("as.vit9696.Lilu", "com.apple.iokit.IOPCIFamily")


def default_zip_path() -> Path:
    return WORKSPACE_ROOT / "upstream" / "IntelHybridCores" / "dist" / ARCHIVE_NAME


def verify_hybridcores_kext(kext_path: Path, expected_ver: str = TARGET_VER) -> dict:
    plist_path = kext_path / "Contents" / "Info.plist"
    bin_path = kext_path / "Contents" / "MacOS" / "IntelHybridCores"
    if not plist_path.is_file():
        raise RuntimeError(f"Missing Info.plist: {plist_path}")
    if not bin_path.is_file() or bin_path.stat().st_size == 0:
        raise RuntimeError(f"Missing Mach-O binary: {bin_path}")

    run(["plutil", "-lint", str(plist_path)])
    info = plistlib.loads(plist_path.read_bytes())
    if info.get("CFBundleIdentifier") != BUNDLE_ID:
        raise RuntimeError(f"Unexpected CFBundleIdentifier: {info.get('CFBundleIdentifier')!r}")
    ver = str(info.get("CFBundleShortVersionString", ""))
    if ver != expected_ver or str(info.get("CFBundleVersion", "")) != expected_ver:
        raise RuntimeError(f"Unexpected version: short={ver!r} bundle={info.get('CFBundleVersion')!r} (want {expected_ver})")

    libs = info.get("OSBundleLibraries", {})
    missing_libs = [lib for lib in REQUIRED_LIBS if lib not in libs]
    if missing_libs:
        raise RuntimeError(f"Missing required OSBundleLibraries: {missing_libs}")

    hv = subprocess.check_output(["otool", "-hv", str(bin_path)], text=True)
    if "X86_64" not in hv or "KEXTBUNDLE" not in hv:
        raise RuntimeError(f"Unexpected Mach-O header:\n{hv}")

    raw = bin_path.read_bytes()
    missing_markers = [m.decode() for m in REQUIRED_MARKERS if m not in raw]
    if missing_markers:
        raise RuntimeError(f"Binary missing required {expected_ver} markers: {missing_markers}")

    run(["codesign", "--verify", "--strict", str(kext_path)])
    return {
        "bundleIdentifier": BUNDLE_ID,
        "version": ver,
        "binarySizeBytes": bin_path.stat().st_size,
        "binarySha256": sha256_file(bin_path),
        "machoUuid": macho_uuid(bin_path),
        "markers": [m.decode() for m in REQUIRED_MARKERS],
    }


def stage_from_zip(zip_path: Path, out_dir: Path, *, expected_sha256: str | None = EXPECTED_ZIP_SHA256) -> dict:
    if not zip_path.is_file():
        raise RuntimeError(f"Missing IntelHybridCores archive: {zip_path}")
    got_sha = sha256_file(zip_path)
    if expected_sha256 and got_sha != expected_sha256:
        raise RuntimeError(f"Archive SHA-256 mismatch: got {got_sha}, expected {expected_sha256}")

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="flmh-ihc-") as td:
        tdir = Path(td)
        run(["ditto", "-x", "-k", str(zip_path), str(tdir)])
        kext = tdir / "IntelHybridCores.kext"
        if not kext.is_dir():
            raise RuntimeError(f"Archive did not contain IntelHybridCores.kext: {zip_path}")
        meta = verify_hybridcores_kext(kext)
        dst = out_dir / "IntelHybridCores.kext"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(kext, dst, symlinks=True)

    report = {
        "component": "IntelHybridCores.kext",
        "license": "MIT",
        "archive": {"name": zip_path.name, "sha256": got_sha},
        "kext": meta,
    }
    write_report(out_dir / "INTELHYBRIDCORES-REPORT.json", report, banner="=== IntelHybridCores.kext Stage Report ===")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=f"Verify and stage IntelHybridCores v{TARGET_VER} for the lab-hybridcores USB slot")
    ap.add_argument("--zip", dest="zip_path", type=Path, default=None, help=f"Path to {ARCHIVE_NAME}")
    ap.add_argument("--out", type=Path, default=DIST, help=f"Output directory (default: subsystems/cpu-pm/dist/{TARGET_VER})")
    ap.add_argument("--verify-only", type=Path, default=None, help="Only verify an already unpacked IntelHybridCores.kext")
    args = ap.parse_args(argv)

    if args.verify_only is not None:
        meta = verify_hybridcores_kext(args.verify_only)
        print(f"PASS: verified {meta['bundleIdentifier']} {meta['version']} ({meta['binarySha256'][:12]})")
        return 0

    zip_path = args.zip_path or default_zip_path()
    stage_from_zip(zip_path, args.out)
    print(f"Staged IntelHybridCores.kext -> {args.out / 'IntelHybridCores.kext'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
