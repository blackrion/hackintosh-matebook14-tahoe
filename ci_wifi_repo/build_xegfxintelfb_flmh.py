#!/usr/bin/env python3
"""
Build XeGfxIntelFB.kext 0.10.9-flmh for HUAWEI MateBook 14 2024 (FLMH-XX-PCB, Intel Arc Xe-LPG 8086:7D55)
combining watchthelight-labs/WTLIntelGfx build harness + zdienos/zenbook-ux3405ma-macos-igpu-passthrough
intelfb.cpp (bootvram + 120Hz VBL + deferred 256x256 HW cursor + Intel DPCD AUX 0x340 OLED HDR brightness).
"""
from pathlib import Path
import hashlib
import os
import plistlib
import shutil

from _ci_lib import (
    codesign_bundle,
    find_sdk,
    git_shallow_clone,
    macho_uuid,
    nm_undef_symbols,
    run,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "build_xegfx"
WTL_DIR = WORK / "WTLIntelGfx"
ZDIENOS_DIR = WORK / "zdienos"
OUTROOT = WORK / "out"
DIST = ROOT / "dist"

VER = "0.10.9"
BUNDLE_ID = "org.watchthelight.XeGfxIntelFB"
# Pinned to exact verified SHAs from efi_reference/XEGFXINTELFB-REPORT-0.10.9.json
WTL_COMMIT = "137618a55b8ae067b44596a7fe759c25b5f1a99b"
ZDIENOS_COMMIT = "2263537374fae99ee9fabf7ac1e2adf23033b006"

REQUIRED_STRINGS = [
    b"boot vram: console",
    b"backlight: handler on",
    b"firmware framebuffer",
    b"VBL: from pipe",
    b"hw cursor waiting",
    b"aux backlight: Intel nits",
    b"backlight: offered display",
    b"hw cursor test: %s set",
    b"hw cursor off: display not as the GOP left it",
]


def main():
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    wtl_sha = git_shallow_clone(WTL_DIR, "https://github.com/watchthelight-labs/WTLIntelGfx.git", rev=WTL_COMMIT)
    zdienos_sha = git_shallow_clone(ZDIENOS_DIR, "https://github.com/zdienos/zenbook-ux3405ma-macos-igpu-passthrough.git", rev=ZDIENOS_COMMIT)

    src_intelfb = ZDIENOS_DIR / "src" / "xeintelfb-lab" / "intelfb.cpp"
    dst_intelfb = WTL_DIR / "kexts" / "XeGfxIntelFB" / "intelfb.cpp"
    assert src_intelfb.is_file(), f"Missing {src_intelfb}"
    shutil.copy2(src_intelfb, dst_intelfb)
    print(f"Copied {src_intelfb} ({src_intelfb.stat().st_size} B) -> {dst_intelfb}", flush=True)

    sdk = find_sdk()
    env = os.environ.copy()
    env.update(SDKROOT=str(sdk), OUTROOT=str(OUTROOT))
    run(["bash", str(WTL_DIR / "build" / "build_xegfxintelfb.sh")], env=env)

    kext_dir = OUTROOT / "XeGfxIntelFB" / "XeGfxIntelFB.kext"
    binary = kext_dir / "Contents" / "MacOS" / "XeGfxIntelFB"
    plist_path = kext_dir / "Contents" / "Info.plist"
    assert binary.is_file(), f"Missing built binary: {binary}"
    assert plist_path.is_file(), f"Missing Info.plist: {plist_path}"

    # Update Info.plist for FLMH 8086:7D55 + APP0002 XeGfxBacklight personality
    info = plistlib.loads(plist_path.read_bytes())
    info["CFBundleVersion"] = VER
    info["CFBundleShortVersionString"] = VER
    info["IOKitPersonalities"]["XeGfxIntelFramebuffer"]["IOPCIMatch"] = "0x7d558086 0x7d678086"
    info["IOKitPersonalities"]["XeGfxBacklight"] = {
        "CFBundleIdentifier": BUNDLE_ID,
        "IOClass": "XeGfxBacklight",
        "IOProviderClass": "IOACPIPlatformDevice",
        "IONameMatch": "APP0002",
        "IOProbeScore": 1000,
    }
    plist_path.write_bytes(plistlib.dumps(info))

    codesign_bundle(kext_dir)

    bin_bytes = binary.read_bytes()
    missing = [s.decode("utf-8") for s in REQUIRED_STRINGS if s not in bin_bytes]
    assert not missing, f"Built XeGfxIntelFB missing required capability strings: {missing}"

    undef_syms = nm_undef_symbols(binary)
    bin_sha = hashlib.sha256(bin_bytes).hexdigest()
    bin_uuid = macho_uuid(binary)
    zip_sha = zip_and_sha256(kext_dir, DIST / "XeGfxIntelFB-0.10.9-flmh.zip", sequester=True)

    write_report(
        DIST / "XEGFXINTELFB-REPORT.json",
        {
            "bundleIdentifier": BUNDLE_ID,
            "version": VER,
            "pciMatch": "0x7d558086 0x7d678086",
            "backlightPersonality": "XeGfxBacklight (APP0002)",
            "wtlCommit": wtl_sha,
            "zdienosCommit": zdienos_sha,
            "sdkUsed": str(sdk),
            "toolchain": toolchain_info(sdk),
            "reproducibilityNote": "Upstream SHAs are pinned; byte-for-byte identity across distinct Xcode/SDK runners is not guaranteed.",
            "binarySize": len(bin_bytes),
            "binaryUUID": bin_uuid,
            "binarySHA256": bin_sha,
            "zipSHA256": zip_sha,
            "requiredStringsVerified": [s.decode("utf-8") for s in REQUIRED_STRINGS],
            "undefinedSymbolCount": len(undef_syms),
            "undefinedSymbols": undef_syms,
            "codesignStrictVerified": True,
        },
        banner="=== XEGFXINTELFB-REPORT.json ===",
    )


if __name__ == "__main__":
    main()
