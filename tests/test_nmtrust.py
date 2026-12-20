#!/usr/bin/env python3
"""Unit and simulation tests for NMTrust tooling (sync and CDHash drift)."""

from __future__ import annotations

import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import tempfile

from _paths import REPO

import check_invariants as ci

SYNC_SH = REPO / "subsystems/security/nmtrust-sync.sh"

def _build_dylib(path: pathlib.Path, seed: int, *, sign: bool = True) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    src = path.with_suffix(".c")
    src.write_text(f"int flmh_nmtrust_test_{seed}(void) {{ return {seed}; }}\n", encoding="utf-8")
    subprocess.run(["cc", "-arch", "x86_64", "-dynamiclib", str(src), "-o", str(path)], check=True, capture_output=True)
    src.unlink()
    if sign:
        subprocess.run(["codesign", "-fs", "-", str(path)], check=True, capture_output=True)
        out = subprocess.run(["codesign", "-dvvv", "--arch", "x86_64", str(path)], capture_output=True, text=True, check=True)
        m = re.search(r"^CDHash=([0-9a-f]{40})\b", out.stderr + "\n" + out.stdout, re.M)
        assert m, f"Missing CDHash for {path}"
        return m.group(1)
    return ""

def sync(*args):
    return subprocess.run(["bash", SYNC_SH, "--dry-run", *args], capture_output=True, text=True)

def test_sync_and_drift(tmp: pathlib.Path) -> None:
    gb = tmp / "GPUBundles"
    xe, nv = (gb / f"{prefix}MTLDriver.bundle/Contents/MacOS" for prefix in ("Xe", "NV"))
    driver = xe / "XeMTLDriver"
    llvm = "air-runtime/libLLVM.dylib"
    paths = [driver, xe / llvm, gb / "xemtl/libvulkan_intel.dylib", nv / "NVMTLDriver"]
    hashes = [_build_dylib(p, seed) for seed, p in enumerate(paths, 1)]
    (nv / "air-runtime").mkdir()
    shutil.copy2(xe / llvm, nv / llvm)  # Same CDHash must be deduplicated
    # Shader caches and non-Mach-O config files must be ignored
    (gb / "xemtl/aircache").mkdir(parents=True, exist_ok=True)
    _build_dylib(gb / "xemtl/aircache/ignored.dylib", 99)
    (gb / "xemtl/nvrm610.conf").write_text("XEMTL_NO_FPS=1\n", encoding="utf-8")

    out_dir = tmp / "sync-out"
    r = sync("--bundles-dir", gb, "--out", out_dir)
    assert r.returncode == 0, f"nmtrust-sync.sh --dry-run failed: {r.stdout}\n{r.stderr}"
    assert "unique_cdhashes=4" in r.stdout, r.stdout

    list_plist = out_dir / "NMTrustList.kext/Contents/Info.plist"
    assert list_plist.is_file()
    info = plistlib.loads(list_plist.read_bytes())
    assert info["CFBundleIdentifier"] == "com.nullmoth.NMTrustList"
    pers = info["IOKitPersonalities"]["NMTrustList"]
    assert pers["CFBundleIdentifier"] == "com.apple.kpi.iokit"
    assert pers["IOClass"] == "IOService" and pers["NMTrustList"] is True
    got_hashes = sorted(h.hex() for h in pers["NMTrustCDHashes"])
    assert got_hashes == sorted(hashes), got_hashes

    # Drift check passes when AuxKC includes com.nullmoth.NMTrustList and all live hashes are covered
    good_km = "com.nullmoth.NMTrustList\t1.0.0\t/Library/Extensions/NMTrustList.kext\n"
    errs, _ = ci.check_nmtrust_drift(bundles_dir=gb, list_plist=list_plist, kmutil_out=good_km)
    assert not errs, f"Unexpected drift error: {errs}"

    # Missing AuxKC entry rejected
    errs, _ = ci.check_nmtrust_drift(bundles_dir=gb, list_plist=list_plist, kmutil_out="org.watchthelight.XeGfxDisplay\t0.5\n")
    assert any("com.nullmoth.NMTrustList" in e for e in errs), errs

    # Updating a dylib without re-syncing triggers CDHash drift failure
    _build_dylib(gb / "xemtl/libvulkan_intel.dylib", 33)
    errs, _ = ci.check_nmtrust_drift(bundles_dir=gb, list_plist=list_plist, kmutil_out=good_km)
    assert any("CDHash drift" in e and "libvulkan_intel.dylib" in e for e in errs), errs

    # Restore original hash and verify stale AuxKC mtime check
    _build_dylib(gb / "xemtl/libvulkan_intel.dylib", 3)
    fake_kc = tmp / "AuxiliaryKernelExtensions.kc"
    fake_kc.write_bytes(b"fakekc")
    old_t = list_plist.stat().st_mtime - 60
    os.utime(fake_kc, (old_t, old_t))
    errs, _ = ci.check_nmtrust_drift(bundles_dir=gb, list_plist=list_plist, auxkc_path=fake_kc, kmutil_out=None)
    assert any("older than" in e for e in errs), errs

    unsigned = gb / "xemtl/libunsigned.dylib"
    _build_dylib(unsigned, 77, sign=False)
    def rejected(error):
        r = sync("--bundles-dir", gb)
        assert r.returncode == 1 and error in r.stdout + r.stderr, r

    rejected("Unsigned Mach-O")
    unsigned.unlink()
    driver.unlink()
    rejected("Required active driver binary missing")
    sync_src = SYNC_SH.read_text()
    inventory = sync_src.split('OLD_INS=""\n', 1)[1].split("# Transactional staging:", 1)[0]
    assert inventory.count("/usr/bin/kmutil") == 1
    script = ('set -euo pipefail\nAUXKC="$1"\n'
              'inspect_mock() { printf "%s" "$OUTPUT"; return "$STATUS"; }\n'
              + inventory.replace("/usr/bin/kmutil", "inspect_mock"))
    for status, output, expected in ((1, "partial", 1), (0, "", 1), (0, "inventory", 0)):
        check = subprocess.run(["/bin/bash", "-c", script, "test", str(SYNC_SH)],
                               env={"OUTPUT": output, "STATUS": str(status)}, capture_output=True)
        assert check.returncode == expected, check
    # Only the post-publication shell fragment, with both system calls replaced.
    # 'set -e' does not catch the first failure in a cmd1 && cmd2 chain.
    tail = sync_src.split('mv -f "$NEWKC" "$AUXKC"\n', 1)[1]
    assert tail.count("/usr/sbin/kcditto") == 1
    script = ('set -euo pipefail\nsync() { echo synced; }\n'
              'copy_mock() { return "$1"; }\n' + tail.replace("/usr/sbin/kcditto", 'copy_mock "$1"'))
    for status in (0, 1):
        check = subprocess.run(["/bin/bash", "-c", script, "test", str(status)],
                               text=True, capture_output=True)
        assert check.returncode == status, check
        assert ("PASS:" in check.stdout) == ("synced" in check.stdout) == (status == 0), check
    for req_tok in ("--allow-missing-kdk", "--kernel", "/Library/Apple/System/Library/Extensions",
                    "com.apple.driver.AppleMobileDevice", "prev-NMTrustList.kext"):
        assert req_tok in sync_src, f"nmtrust-sync.sh missing required live AuxKC guard: {req_tok}"

    # If host has live /Library/GPUBundles/XeMTLDriver.bundle, exercise dry-run against real stack
    live_drv = pathlib.Path("/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver")
    if live_drv.is_file():
        r_live = sync()
        assert r_live.returncode == 0, f"Live GPUBundles dry-run failed: {r_live.stdout}\n{r_live.stderr}"
        m = re.search(r"unique_cdhashes=(\d+)", r_live.stdout)
        assert m and int(m.group(1)) >= 17, r_live.stdout

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="flmh-nmtrust-test-") as td:
        test_sync_and_drift(pathlib.Path(td))
    print("PASS: test_nmtrust.py (sync, CDHash drift)")
