#!/usr/bin/env python3
"""
Build Tahoe-safe VoodooI2C.kext (2.9.2-flmh) + VoodooI2CHID.kext for HUAWEI MateBook 14 2024
(FLMH-XX-PCB, Intel Meteor Lake LPSS I2C0 8086:7E78, Goodix GXTP7863 @ 0x5D).

Combines:
- Upstream VoodooI2C/VoodooI2C commit 1b660b6 (includes PR #589 metaCast("VoodooGPIO") Tahoe
  page-fault fix, PR #595 GPIO interrupt type fix, PR #596 VoodooI2CHID PR #82/#85/#86 PTP
  surface/button switches + Latency Mode normal + device descriptor fallback and VoodooGPIO
  PR #23 GPI_IE mask-before-clear fix)
- Pinned acidanthera/MacKernelSDK commit a2ba595 (prevents IOHIDEventService vtable mismatch)
- Pinned acidanthera/VoodooInput commit d897813 (reproducible compiled Debug+Release SDK)
- Goodix GXTP7863 VoodooI2CHID-glitch-guard.patch + minimal direct-config VoodooI2CHID-ptp-switches.patch
- Exact Meteor Lake I2C0 personality (IOPCIMatch = 0x7e788086 only, never touching I2C1 7E79)
"""
import json
from pathlib import Path
import plistlib
import shutil
import sys

from _ci_lib import (
    codesign_bundle,
    git_shallow_clone,
    macho_uuid,
    run,
    sha256_file,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
PATCH_DIR = REPO_ROOT / "macos" / "modules" / "touchpad"
MTL_GPIO_DIR = PATCH_DIR / "voodoogpio-mtl"
MTL_GPIO_BUILDER = MTL_GPIO_DIR / "build_voodoogpio_mtl.py"
WORK = SCRIPT_DIR / "build_voodooi2c"
V2C_DIR = WORK / "VoodooI2C"
DIST = SCRIPT_DIR / "dist"

VOODOOI2C_COMMIT = "1b660b65a9d82965c07df7be49c9ab468fb666b9"
MACKERNELSDK_COMMIT = "a2ba595133100d5d3bba02c54819b46b792ed6aa"
VOODOOINPUT_REPO = "https://github.com/acidanthera/VoodooInput.git"
VOODOOINPUT_COMMIT = "d897813718c2ef9ad143b6a86240fe52dcb1693e"
FLMH_VER = "2.9.2"
REQUIRED_MTL_GPIO_MATCH = ("INTC105E", "INTC1083")


def build_pinned_voodooinput(vi_src: Path, mks_src: Path, dest_dir: Path) -> str:
    """Clone and compile pinned VoodooInput (Debug + Release) using pinned MacKernelSDK."""
    vi_sha = git_shallow_clone(vi_src, VOODOOINPUT_REPO, VOODOOINPUT_COMMIT)
    shutil.copytree(mks_src, vi_src / "MacKernelSDK", symlinks=True)
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for cfg in ("Debug", "Release"):
        run(["xcodebuild", "-configuration", cfg], cwd=vi_src)
        built_kext = vi_src / "build" / cfg / "VoodooInput.kext"
        assert built_kext.is_dir(), f"Missing built VoodooInput {cfg} kext: {built_kext}"
        if cfg == "Debug":
            sdk_hdr = built_kext / "Contents" / "Resources" / "VoodooInputMultitouch" / "VoodooInputMessages.h"
            assert sdk_hdr.is_file(), f"Missing VoodooInput SDK header: {sdk_hdr}"
        cfg_dest = dest_dir / cfg
        cfg_dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(built_kext), str(cfg_dest / "VoodooInput.kext"))
        dsym = vi_src / "build" / cfg / "VoodooInput.kext.dSYM"
        if dsym.is_dir():
            shutil.move(str(dsym), str(cfg_dest / "VoodooInput.kext.dSYM"))
    return vi_sha


def verify_mtl_voodoogpio_plugin(gpio_kext: Path) -> dict:
    """Fail packaging if nested VoodooGPIO.kext lacks Meteor Lake-P (INTC1083) personality or binary."""
    plist_path = gpio_kext / "Contents" / "Info.plist"
    bin_path = gpio_kext / "Contents" / "MacOS" / "VoodooGPIO"
    assert plist_path.is_file(), f"Missing nested VoodooGPIO Info.plist: {plist_path}"
    assert bin_path.is_file() and bin_path.stat().st_size > 0, f"Missing nested VoodooGPIO binary: {bin_path}"

    ginfo = plistlib.loads(plist_path.read_bytes())
    pers = ginfo.get("IOKitPersonalities", {})
    mtl = pers.get("VoodooGPIOMeteorLakeP")
    assert isinstance(mtl, dict), "Missing VoodooGPIOMeteorLakeP personality in nested VoodooGPIO.kext!"
    assert mtl.get("IOClass") == "VoodooGPIOMeteorLakeP", f"Unexpected IOClass: {mtl.get('IOClass')!r}"
    matches = mtl.get("IONameMatch") or []
    for cid in REQUIRED_MTL_GPIO_MATCH:
        assert cid in matches, f"Nested VoodooGPIO.kext missing {cid} in IONameMatch ({matches!r})!"

    raw_bin = bin_path.read_bytes()
    for marker in (b"VoodooGPIOMeteorLakeP", b"GPP_C_9"):
        assert marker in raw_bin, f"Nested VoodooGPIO binary missing expected marker {marker!r}!"

    return {
        "personality": "VoodooGPIOMeteorLakeP",
        "compatible_ids": list(matches),
        "personalities_count": len(pers),
        "binary_sha256": sha256_file(bin_path),
    }


def main():
    glitch_patch = PATCH_DIR / "VoodooI2CHID-glitch-guard.patch"
    ptp_patch = PATCH_DIR / "VoodooI2CHID-ptp-switches.patch"
    lpss_patch = PATCH_DIR / "VoodooI2C-mtl-lpss-d3-pm.patch"
    gpio_mtl_patch = MTL_GPIO_DIR / "0001-voodoogpio-intel-rebased-fa247b0.patch"
    assert glitch_patch.is_file(), f"Missing {glitch_patch}"
    assert ptp_patch.is_file(), f"Missing {ptp_patch}"
    assert lpss_patch.is_file(), f"Missing {lpss_patch}"
    assert MTL_GPIO_BUILDER.is_file(), f"Missing {MTL_GPIO_BUILDER}"
    assert gpio_mtl_patch.is_file(), f"Missing {gpio_mtl_patch}"

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    # 1. Clone VoodooI2C pinned to 1b660b6 with recursive submodules & MacKernelSDK pinned to a2ba595
    v2c_sha = git_shallow_clone(V2C_DIR, "https://github.com/VoodooI2C/VoodooI2C.git", VOODOOI2C_COMMIT, recursive=True)
    mks_sha = git_shallow_clone(V2C_DIR / "MacKernelSDK", "https://github.com/acidanthera/MacKernelSDK.git", MACKERNELSDK_COMMIT)

    # 2. Build pinned VoodooInput Debug + Release SDKs (matches VoodooI2C CI layout)
    vi_sha = build_pinned_voodooinput(WORK / "VoodooInput", V2C_DIR / "MacKernelSDK", V2C_DIR / "Dependencies" / "VoodooInput")

    # 3. Apply samwu07 Goodix glitch-guard + PTP switches patches to VoodooI2CHID,
    #    plus Meteor Lake I2C0 LPSS D3 PM context save/restore patch to VoodooI2C
    hid_root = V2C_DIR / "VoodooI2C Satellites" / "VoodooI2CHID"
    run(["patch", "-p1", "--batch", "--forward"], cwd=hid_root, input=glitch_patch.read_bytes())
    run(["patch", "-p1", "--batch", "--forward"], cwd=hid_root / "VoodooI2CHID", input=ptp_patch.read_bytes())
    run(["patch", "-p1", "--batch", "--forward"], cwd=V2C_DIR, input=lpss_patch.read_bytes())

    # 4. Add exact Meteor Lake I2C0 (0x7e788086) personality to VoodooI2C Info.plist
    src_plist = V2C_DIR / "VoodooI2C" / "VoodooI2C" / "Info.plist"
    info = plistlib.loads(src_plist.read_bytes())
    info["IOKitPersonalities"]["VoodooI2CPCIMeteorLakeController"] = {
        "I2CClkRate": 133000000,
        "I2CSdaHoldTimeNs": 42,
        "I2CSdaFallingTimeNs": 171,
        "I2CSclFallingTimeNs": 208,
        "CFBundleIdentifier": "com.alexandred.VoodooI2C",
        "IOClass": "VoodooI2CPCIController",
        "IOPCIMatch": "0x7e788086",
        "IOProbeScore": 9999,
        "IOProviderClass": "IOPCIDevice",
    }
    src_plist.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=False))

    # 5. Build Release with xcodebuild (matches VoodooI2C CI)
    build_dir = V2C_DIR / "build"
    run([
        "xcodebuild",
        "-workspace", "VoodooI2C.xcworkspace",
        "-scheme", "VoodooI2C",
        "-derivedDataPath", str(build_dir),
        "-jobs", "1",
        "-configuration", "Release",
        "CODE_SIGNING_ALLOWED=NO",
    ], cwd=V2C_DIR)

    prod_dir = build_dir / "Build" / "Products" / "Release"
    v2c_kext = prod_dir / "VoodooI2C.kext"
    hid_kext = prod_dir / "VoodooI2CHID.kext"
    svc_kext = v2c_kext / "Contents" / "PlugIns" / "VoodooI2CServices.kext"
    gpio_kext = v2c_kext / "Contents" / "PlugIns" / "VoodooGPIO.kext"
    for p in (v2c_kext, hid_kext, svc_kext, gpio_kext):
        assert p.is_dir(), f"Missing {p}"

    # Stamp CFBundleShortVersionString & CFBundleVersion = 2.9.2 on built VoodooI2C.kext
    built_v2c_plist = v2c_kext / "Contents" / "Info.plist"
    v2c_info = plistlib.loads(built_v2c_plist.read_bytes())
    v2c_info["CFBundleShortVersionString"] = FLMH_VER
    v2c_info["CFBundleVersion"] = FLMH_VER
    assert v2c_info["IOKitPersonalities"]["VoodooI2CPCIMeteorLakeController"]["IOPCIMatch"] == "0x7e788086"
    built_v2c_plist.write_bytes(plistlib.dumps(v2c_info, fmt=plistlib.FMT_XML, sort_keys=False))

    # Verify glitch-guard, ptp-switches, and metaCast("VoodooGPIO") Tahoe fix strings
    hid_bin = hid_kext / "Contents" / "MacOS" / "VoodooI2CHID"
    hid_bytes = hid_bin.read_bytes()
    for needle in (b"-vi2c-no-glitch-guard", b"-vi2c-no-vote", b"vi2c-idle-ms", b"Precision Touchpad"):
        assert needle in hid_bytes, f"Missing expected patch string {needle!r} in VoodooI2CHID binary!"
    v2c_bin = v2c_kext / "Contents" / "MacOS" / "VoodooI2C"
    v2c_bytes = v2c_bin.read_bytes()
    assert b"VoodooGPIO" in v2c_bytes, "Missing VoodooGPIO metaCast string in VoodooI2C!"
    assert b"MeteorLakeLPSSContextRestored" in v2c_bytes, "Missing MeteorLakeLPSSContextRestored string in VoodooI2C!"

    # Build and inject native Meteor Lake-P (INTC1083) VoodooGPIO.kext using the standalone reproducible builder
    gpio_ref_dir = WORK / "voodoogpio_ref"
    gpio_out_dir = WORK / "voodoogpio_mtl_out"
    gpio_ref_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(gpio_kext / "Contents" / "MacOS" / "VoodooGPIO", gpio_ref_dir / "VoodooGPIO")
    shutil.copy2(gpio_kext / "Contents" / "Info.plist", gpio_ref_dir / "Info.plist")
    shutil.copy2(v2c_kext / "Contents" / "MacOS" / "VoodooI2C", gpio_ref_dir / "VoodooI2C")
    run([
        sys.executable,
        str(MTL_GPIO_BUILDER),
        "--src", str(V2C_DIR / "Dependencies" / "VoodooGPIO"),
        "--sdk", str(V2C_DIR / "MacKernelSDK"),
        "--ref-dir", str(gpio_ref_dir),
        "--out-dir", str(gpio_out_dir),
    ], cwd=REPO_ROOT)
    built_mtl_gpio = gpio_out_dir / "VoodooGPIO.kext"
    assert built_mtl_gpio.is_dir(), f"Missing built Meteor Lake VoodooGPIO.kext: {built_mtl_gpio}"
    shutil.rmtree(gpio_kext)
    shutil.copytree(built_mtl_gpio, gpio_kext, symlinks=True)
    gpio_attest = verify_mtl_voodoogpio_plugin(gpio_kext)
    gpio_mtl_report_path = gpio_out_dir / "VOODOOGPIO-MTL-REPORT.json"
    gpio_mtl_report = json.loads(gpio_mtl_report_path.read_text(encoding="utf-8"))
    shutil.copy2(gpio_mtl_report_path, DIST / "VOODOOGPIO-MTL-REPORT.json")

    for k in (v2c_kext, hid_kext):
        codesign_bundle(k, deep=True)

    stage = WORK / "stage"
    stage.mkdir(parents=True, exist_ok=True)
    shutil.copytree(v2c_kext, stage / "VoodooI2C.kext", symlinks=True)
    shutil.copytree(hid_kext, stage / "VoodooI2CHID.kext", symlinks=True)

    zip_path = DIST / "VoodooI2C-FLMH-Tahoe.zip"
    zip_sha = zip_and_sha256(Path("."), zip_path, cwd=stage)

    gpio_bin = gpio_kext / "Contents" / "MacOS" / "VoodooGPIO"
    write_report(
        DIST / "VOODOOI2C-REPORT.json",
        {
            "version": FLMH_VER,
            "voodooi2c_commit": v2c_sha,
            "mackernelsdk_commit": mks_sha,
            "voodooinput_commit": vi_sha,
            "unpinned_dependencies": [],
            "toolchain": toolchain_info(),
            "pci_match": "0x7e788086",
            "patches": [glitch_patch.name, ptp_patch.name, lpss_patch.name, gpio_mtl_patch.name],
            "voodoogpio_mtl": {
                **gpio_attest,
                "commit": gpio_mtl_report["voodoogpioCommit"],
                "abi": gpio_mtl_report["abi"],
            },
            "uuid": {
                "VoodooI2C": macho_uuid(v2c_bin),
                "VoodooI2CHID": macho_uuid(hid_bin),
                "VoodooGPIO": macho_uuid(gpio_bin),
            },
            "sha256": {
                "VoodooI2C": sha256_file(v2c_bin),
                "VoodooI2CHID": sha256_file(hid_bin),
                "VoodooI2CServices": sha256_file(svc_kext / "Contents" / "MacOS" / "VoodooI2CServices"),
                "VoodooGPIO": sha256_file(gpio_bin),
                "zip": zip_sha,
            },
        },
    )
    print(f"SUCCESS: Built {zip_path} ({zip_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
