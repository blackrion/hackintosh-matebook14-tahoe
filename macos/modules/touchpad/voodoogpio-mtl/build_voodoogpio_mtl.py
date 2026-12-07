#!/usr/bin/env python3
"""
Standalone reproducible offline builder for VoodooGPIO.kext with Intel Meteor Lake-P /
Arrow Lake-H (INTC1083 / INTC105E) support on top of pinned upstream VoodooGPIO@fa247b0
(matching VoodooI2C 2.9.2 / commit 1b660b65a9d82965c07df7be49c9ab468fb666b9).

Compiles directly with Command Line Tools (xcrun clang++) + pinned MacKernelSDK@a2ba595,
preserving all 10 upstream personalities (AMD, AlderLakeN/S, CannonLakeH/LP, IceLakeLP,
SunrisePointH/LP, TigerLakeH/LP) plus VoodooGPIOMeteorLakeP.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent
PATCH_FILE = MOD_DIR / "0001-voodoogpio-intel-rebased-fa247b0.patch"
MTL_HPP = MOD_DIR / "VoodooGPIOMeteorLakeP.hpp"
MTL_CPP = MOD_DIR / "VoodooGPIOMeteorLakeP.cpp"
KMOD_C = MOD_DIR / "kmod.c"

VOODOOGPIO_REPO = "https://github.com/VoodooI2C/VoodooGPIO.git"
VOODOOGPIO_COMMIT = "fa247b01d4bd581638b7da556a82d6449052d578"
MACKERNELSDK_REPO = "https://github.com/acidanthera/MacKernelSDK.git"
MACKERNELSDK_COMMIT = "a2ba595133100d5d3bba02c54819b46b792ed6aa"

EXPECTED_PERSONALITIES = (
    "VoodooGPIOAMD",
    "VoodooGPIOAlderLakeN",
    "VoodooGPIOAlderLakeS",
    "VoodooGPIOCannonLakeH",
    "VoodooGPIOCannonLakeLP",
    "VoodooGPIOIceLakeLP",
    "VoodooGPIOMeteorLakeP",
    "VoodooGPIOSunrisePointH",
    "VoodooGPIOSunrisePointLP",
    "VoodooGPIOTigerLakeH",
    "VoodooGPIOTigerLakeLP",
)

SOURCES = (
    "VoodooGPIO.cpp",
    "VoodooGPIOAMD.cpp",
    "VoodooGPIOIntel.cpp",
    "VoodooGPIOSunrisePointH.cpp",
    "VoodooGPIOSunrisePointLP.cpp",
    "CannonLake-H/VoodooGPIOCannonLakeH.cpp",
    "CannonLake-LP/VoodooGPIOCannonLakeLP.cpp",
    "IceLake-LP/VoodooGPIOIceLakeLP.cpp",
    "TigerLake-LP/VoodooGPIOTigerLakeLP.cpp",
    "TigerLake-H/VoodooGPIOTigerLakeH.cpp",
    "AlderLake-S/VoodooGPIOAlderLakeS.cpp",
    "AlderLake-N/VoodooGPIOAlderLakeN.cpp",
    "MeteorLake-P/VoodooGPIOMeteorLakeP.cpp",
)


def run(cmd: list[str], cwd: Path | None = None, capture: bool = False) -> str:
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    return res.stdout if capture else ""


def ensure_pinned_repo(dest: Path, url: str, commit: str, existing: Path | None) -> Path:
    if existing is not None:
        assert existing.is_dir(), f"Missing directory: {existing}"
        if (existing / ".git").exists():
            head = run(["git", "-C", str(existing), "rev-parse", "HEAD"], capture=True).strip()
            assert head == commit, f"{existing} HEAD {head} != pinned {commit}"
            dirty = run(["git", "-C", str(existing), "status", "--porcelain"], capture=True).strip()
            assert not dirty, f"{existing} has uncommitted changes:\n{dirty}"
        return existing
    run(["git", "clone", "--no-checkout", url, str(dest)])
    run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", commit])
    run(["git", "-C", str(dest), "checkout", commit])
    head = run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture=True).strip()
    assert head == commit, f"Cloned HEAD {head} != pinned {commit}"
    return dest


def build_info_plist(src_plist: Path, ref_plist: Path | None) -> bytes:
    base_path = ref_plist if (ref_plist and ref_plist.is_file()) else src_plist
    info = plistlib.loads(base_path.read_bytes())
    info["CFBundleExecutable"] = "VoodooGPIO"
    info["CFBundleIdentifier"] = "org.coolstar.VoodooGPIO"
    info["CFBundleName"] = "VoodooGPIO"
    info["CFBundleShortVersionString"] = "1.1"
    info["CFBundleVersion"] = "1.1"
    info["OSBundleCompatibleVersion"] = "1.1"
    info.setdefault("LSMinimumSystemVersion", "10.12")
    info["IOKitPersonalities"]["VoodooGPIOMeteorLakeP"] = {
        "CFBundleIdentifier": "org.coolstar.VoodooGPIO",
        "IOClass": "VoodooGPIOMeteorLakeP",
        "IONameMatch": ["INTC105E", "INTC1083"],
        "IOProviderClass": "IOService",
    }
    for name in EXPECTED_PERSONALITIES:
        assert name in info["IOKitPersonalities"], f"Missing personality {name} in Info.plist"
    return plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=True)


def nm_undef(binary: Path) -> set[str]:
    out = run(["nm", "-u", str(binary)], capture=True)
    return {ln.strip() for ln in out.splitlines() if ln.strip()}


def nm_exports(binary: Path) -> set[str]:
    out = run(["nm", "-gU", str(binary)], capture=True)
    syms: set[str] = set()
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            syms.add(parts[2])
    return syms


def macho_uuid(binary: Path) -> str:
    out = run(["dwarfdump", "--uuid", str(binary)], capture=True)
    m = re.search(r"UUID:\s*([0-9A-Fa-f-]+)", out)
    assert m, f"Could not read UUID from {binary}"
    return m.group(1)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_kext(src_dir: Path | None, sdk_dir: Path | None, ref_dir: Path | None, out_dir: Path) -> dict:
    for req in (PATCH_FILE, MTL_HPP, MTL_CPP, KMOD_C):
        assert req.is_file(), f"Missing module file: {req}"

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="voodoogpio-mtl-build.") as td:
        tmp = Path(td)
        pinned_src = ensure_pinned_repo(tmp / "src_git", VOODOOGPIO_REPO, VOODOOGPIO_COMMIT, src_dir)
        pinned_sdk = ensure_pinned_repo(tmp / "sdk_git", MACKERNELSDK_REPO, MACKERNELSDK_COMMIT, sdk_dir)
        assert (pinned_sdk / "Headers").is_dir(), f"Missing MacKernelSDK Headers in {pinned_sdk}"
        assert (pinned_sdk / "Library" / "x86_64" / "libkmod.a").is_file(), f"Missing libkmod.a in {pinned_sdk}"

        work_src = tmp / "src"
        shutil.copytree(pinned_src, work_src, symlinks=True)
        subprocess.run(
            ["patch", "-d", str(work_src), "-p1", "--batch", "--forward"],
            input=PATCH_FILE.read_bytes(),
            check=True,
        )

        mtl_dir = work_src / "VoodooGPIO" / "MeteorLake-P"
        mtl_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(MTL_HPP, mtl_dir / "VoodooGPIOMeteorLakeP.hpp")
        shutil.copy2(MTL_CPP, mtl_dir / "VoodooGPIOMeteorLakeP.cpp")

        res_dir = Path(run(["xcrun", "clang", "-print-resource-dir"], capture=True).strip())
        common_flags = [
            "-arch", "x86_64",
            "-mmacosx-version-min=10.12",
            "-mkernel",
            "-Os",
            "-fno-common",
            "-fno-builtin",
            "-fno-stack-protector",
            "-nostdinc",
            "-DKERNEL",
            "-DKERNEL_PRIVATE",
            "-DDRIVER_PRIVATE",
            "-D__APPLE_API_PRIVATE",
            f"-I{pinned_sdk / 'Headers'}",
            "-isystem", str(res_dir / "include"),
        ]
        cxx_flags = common_flags + [
            "-fapple-kext",
            "-std=gnu++11",
            "-fno-exceptions",
            "-fno-rtti",
            "-fno-threadsafe-statics",
            "-fno-use-cxa-atexit",
            "-Wno-deprecated-declarations",
            "-Wno-inconsistent-missing-override",
            "-Wno-macro-redefined",
            "-Wno-writable-strings",
        ]

        obj_dir = tmp / "obj"
        obj_dir.mkdir()
        objects: list[str] = []
        gpio_root = work_src / "VoodooGPIO"
        for rel in SOURCES:
            src_f = gpio_root / rel
            assert src_f.is_file(), f"Missing source: {src_f}"
            obj_f = obj_dir / (src_f.stem + ".o")
            run(["xcrun", "clang++"] + cxx_flags + ["-c", str(src_f), "-o", str(obj_f)])
            objects.append(str(obj_f))

        kmod_o = obj_dir / "kmod.o"
        run(["xcrun", "clang"] + common_flags + ["-std=gnu99", "-c", str(KMOD_C), "-o", str(kmod_o)])

        out_bin_tmp = tmp / "VoodooGPIO"
        run(
            [
                "xcrun", "clang++",
                "-arch", "x86_64",
                "-mmacosx-version-min=10.12",
                "-nostdlib",
                "-Wl,-kext,-export_dynamic",
                "-o", str(out_bin_tmp),
            ]
            + objects
            + [
                str(kmod_o),
                f"-L{pinned_sdk / 'Library' / 'x86_64'}",
                "-lkmodc++",
                "-lkmod",
                str(res_dir / "lib" / "darwin" / "libclang_rt.cc_kext.a"),
            ]
        )

        kext_dir = out_dir / "VoodooGPIO.kext"
        if kext_dir.exists():
            shutil.rmtree(kext_dir)
        macos_dir = kext_dir / "Contents" / "MacOS"
        macos_dir.mkdir(parents=True)
        final_bin = macos_dir / "VoodooGPIO"
        shutil.copy2(out_bin_tmp, final_bin)
        os.chmod(final_bin, 0o755)

        ref_plist = (ref_dir / "Info.plist") if ref_dir else None
        plist_bytes = build_info_plist(gpio_root / "Info.plist", ref_plist)
        plist_dst = kext_dir / "Contents" / "Info.plist"
        plist_dst.write_bytes(plist_bytes)
        os.chmod(plist_dst, 0o644)

        run(["codesign", "--force", "--sign", "-", "--timestamp=none", str(kext_dir)])
        run(["codesign", "--verify", "--deep", "--strict", str(kext_dir)])

        raw_bin = final_bin.read_bytes()
        for marker in (
            b"VoodooGPIOMeteorLakeP",
            b"Loading GPIO Data for MeteorLake-P",
            b"GPP_C_9",
            b"org.coolstar.VoodooGPIO\x00",
        ):
            assert marker in raw_bin, f"Missing marker {marker!r} in built VoodooGPIO"

        new_undef = nm_undef(final_bin)
        new_exports = nm_exports(final_bin)
        assert "__ZN21VoodooGPIOMeteorLakeP5startEP9IOService" in new_exports

        abi_report: dict = {
            "undefinedSymbolCount": len(new_undef),
            "exportedSymbolCount": len(new_exports),
        }
        if ref_dir is not None:
            ref_gpio = ref_dir / "VoodooGPIO"
            ref_i2c = ref_dir / "VoodooI2C"
            if ref_gpio.is_file():
                ref_undef = nm_undef(ref_gpio)
                extra_undef = sorted(new_undef - ref_undef)
                removed_undef = sorted(ref_undef - new_undef)
                assert not extra_undef, f"Unexpected extra undefined kernel symbols: {extra_undef}"
                ref_base_exp = {s for s in nm_exports(ref_gpio) if "VoodooGPIO" in s and "MeteorLake" not in s}
                new_base_exp = {s for s in new_exports if "VoodooGPIO" in s and "MeteorLake" not in s}
                missing_base = sorted(ref_base_exp - new_base_exp)
                assert not missing_base, f"Missing base VoodooGPIO exports vs ref: {missing_base}"
                abi_report["refUndefinedSymbolCount"] = len(ref_undef)
                abi_report["extraUndefinedSymbols"] = extra_undef
                abi_report["removedUndefinedSymbols"] = removed_undef
                abi_report["missingBaseExports"] = missing_base
            if ref_i2c.is_file():
                i2c_needs = {s for s in nm_undef(ref_i2c) if "gpio" in s.lower()}
                missing_i2c = sorted(i2c_needs - new_exports)
                assert not missing_i2c, f"Missing symbols required by VoodooI2C: {missing_i2c}"
                abi_report["voodooI2CGpioNeeds"] = len(i2c_needs)
                abi_report["missingForVoodooI2C"] = missing_i2c

        clang_ver = run(["xcrun", "clang++", "--version"], capture=True).splitlines()[0].strip()
        report = {
            "voodoogpioCommit": VOODOOGPIO_COMMIT,
            "macKernelSdkCommit": MACKERNELSDK_COMMIT,
            "patch": PATCH_FILE.name,
            "unitsCompiled": len(SOURCES) + 1,
            "personalities": list(EXPECTED_PERSONALITIES),
            "binarySize": final_bin.stat().st_size,
            "binaryUUID": macho_uuid(final_bin),
            "binarySHA256": sha256_file(final_bin),
            "codesignStrictVerified": True,
            "clangVersion": clang_ver,
            "abi": abi_report,
        }
        (out_dir / "VOODOOGPIO-MTL-REPORT.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline builder for VoodooGPIO.kext with Meteor Lake-P (INTC1083) support")
    ap.add_argument("--src", type=Path, default=None, help="Existing clean VoodooGPIO@fa247b0 checkout")
    ap.add_argument("--sdk", type=Path, default=None, help="Existing clean MacKernelSDK@a2ba595 checkout")
    ap.add_argument("--ref-dir", type=Path, default=None, help="Optional dir with ref VoodooGPIO, VoodooI2C, Info.plist")
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory for VoodooGPIO.kext and report")
    args = ap.parse_args()

    src = args.src or (Path(os.environ["VOODOOGPIO_SRC"]) if os.environ.get("VOODOOGPIO_SRC") else None)
    sdk = args.sdk or (Path(os.environ["MAC_KERNEL_SDK"]) if os.environ.get("MAC_KERNEL_SDK") else None)
    report = build_kext(src, sdk, args.ref_dir, args.out_dir)
    print(json.dumps(report, indent=2))
    print(f"PASS: built {args.out_dir / 'VoodooGPIO.kext'} (UUID={report['binaryUUID']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
