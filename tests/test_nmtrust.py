#!/usr/bin/env python3
"""Unit and simulation tests for NMTrust tooling (sync, ctl, recover, CDHash drift)."""

from __future__ import annotations

import copy
import json
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402

import check_invariants as ci

SYNC_SH = REPO / "subsystems/security/nmtrust-sync.sh"
CTL_SH = REPO / "subsystems/security/nmtrust-ctl.sh"
RECOVER_SH = REPO / "subsystems/security/nmtrust-recover.sh"
RECOVER_PLIST = REPO / "subsystems/security/com.flmh.nmtrust-recover.plist"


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


def _run(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(cmd, capture_output=True, text=True, env=merged, check=False)


def test_sync_and_drift(tmp: pathlib.Path) -> None:
    gb = tmp / "GPUBundles"
    h_drv = _build_dylib(gb / "XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver", 1)
    h_llvm = _build_dylib(gb / "XeMTLDriver.bundle/Contents/MacOS/air-runtime/libLLVM.dylib", 2)
    h_vk = _build_dylib(gb / "xemtl/libvulkan_intel.dylib", 3)
    h_nv = _build_dylib(gb / "NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver", 4)
    # Identical air-runtime copy in NVMTL should deduplicate cleanly
    shutil.copy2(
        gb / "XeMTLDriver.bundle/Contents/MacOS/air-runtime/libLLVM.dylib",
        gb / "NVMTLDriver.bundle/Contents/MacOS/air-runtime/libLLVM.dylib",
    ) if (gb / "NVMTLDriver.bundle/Contents/MacOS/air-runtime").mkdir(parents=True, exist_ok=True) is None else None
    # Shader caches and non-Mach-O config files must be ignored
    (gb / "xemtl/aircache").mkdir(parents=True, exist_ok=True)
    _build_dylib(gb / "xemtl/aircache/ignored.dylib", 99)
    (gb / "xemtl/nvrm610.conf").write_text("XEMTL_NO_FPS=1\n", encoding="utf-8")

    out_dir = tmp / "sync-out"
    r = _run(["bash", str(SYNC_SH), "--dry-run", "--bundles-dir", str(gb), "--out", str(out_dir)])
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
    assert got_hashes == sorted([h_drv, h_llvm, h_vk, h_nv]), got_hashes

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

    # Unsigned Mach-O stops nmtrust-sync.sh
    _build_dylib(gb / "xemtl/libunsigned.dylib", 77, sign=False)
    r_un = _run(["bash", str(SYNC_SH), "--dry-run", "--bundles-dir", str(gb)])
    assert r_un.returncode != 0 and "Unsigned Mach-O" in (r_un.stdout + r_un.stderr), r_un.stdout + r_un.stderr
    (gb / "xemtl/libunsigned.dylib").unlink()

    # Missing XeMTLDriver stops nmtrust-sync.sh
    (gb / "XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver").unlink()
    r_miss = _run(["bash", str(SYNC_SH), "--dry-run", "--bundles-dir", str(gb)])
    assert r_miss.returncode != 0 and "Required active driver binary missing" in (r_miss.stdout + r_miss.stderr), r_miss.stdout + r_miss.stderr

    # Static safety assertions for live kmutil AuxKC build & transactional rollback
    sync_src = SYNC_SH.read_text(encoding="utf-8")
    for req_tok in (
        "--allow-missing-kdk",
        "--kernel",
        "/Library/Apple/System/Library/Extensions",
        "com.apple.driver.AppleMobileDevice",
        "prev-NMTrustList.kext",
    ):
        assert req_tok in sync_src, f"nmtrust-sync.sh missing required live AuxKC guard: {req_tok}"

    # If host has live /Library/GPUBundles/XeMTLDriver.bundle, exercise dry-run against real stack
    live_drv = pathlib.Path("/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver")
    if live_drv.is_file():
        r_live = _run(["bash", str(SYNC_SH), "--dry-run"])
        assert r_live.returncode == 0, f"Live GPUBundles dry-run failed: {r_live.stdout}\n{r_live.stderr}"
        m = re.search(r"unique_cdhashes=(\d+)", r_live.stdout)
        assert m and int(m.group(1)) >= 17, r_live.stdout


def test_ctl_lifecycle(tmp: pathlib.Path) -> None:
    base_cfg = plistlib.loads((REPO / "efi/reference/OC/config.plist").read_bytes())
    # Start from pre-NMTrust baseline (remove NMTrust.kext to test arm-step1 insertion)
    pre_cfg = copy.deepcopy(base_cfg)
    pre_cfg["Kernel"]["Add"] = [e for e in pre_cfg["Kernel"]["Add"] if e.get("BundlePath") != "NMTrust.kext"]
    cfg_path = tmp / "OC/config.plist"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_bytes(plistlib.dumps(pre_cfg, fmt=plistlib.FMT_XML, sort_keys=False))
    state_dir = tmp / "state"

    # arm-step1 --dry-run does not mutate config
    before_bytes = cfg_path.read_bytes()
    r = _run(["bash", str(CTL_SH), "arm-step1", "--config", str(cfg_path), "--dry-run"])
    assert r.returncode == 0 and "DRY-RUN (arm-step1)" in r.stdout, r.stdout + r.stderr
    assert cfg_path.read_bytes() == before_bytes

    # arm-step1 real write against temp config inserts NMTrust right after Lilu & preserves AMFI args
    r = _run(["bash", str(CTL_SH), "arm-step1", "--config", str(cfg_path)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert (cfg_path.parent / "config.plist.nmtrust-backup").is_file()
    c1 = plistlib.loads(cfg_path.read_bytes())
    kadd = c1["Kernel"]["Add"]
    i_lilu = next(i for i, e in enumerate(kadd) if e["BundlePath"] == "Lilu.kext")
    i_nm = next(i for i, e in enumerate(kadd) if e["BundlePath"] == "NMTrust.kext")
    assert i_nm == i_lilu + 1 and kadd[i_nm]["Enabled"] is True and kadd[i_nm]["MinKernel"] == "25.0.0"
    assert not ci.check_plist(cfg_path, acpi_dir=REPO / "efi/reference/OC/ACPI", allow_missing_kext_dir=True)[0]

    # Proof-gate negative controls: on must refuse without full proof and touch nothing
    bad_proofs = [
        ({"debug.nmtrust_routed": 1, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 5}, "26.7.3"),
        ({"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 16, "debug.nmtrust_allowed": 5}, "26.7.3"),
        ({"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 0}, "26.7.3"),
        ({"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 5}, "15.7.3"),
    ]
    snap_step1 = cfg_path.read_bytes()
    for sysctls, osver in bad_proofs:
        r_bad = _run(
            ["bash", str(CTL_SH), "on", "--config", str(cfg_path), "--state-dir", str(state_dir)],
            env={"FLMH_NMTRUST_TEST_SYSCTL": json.dumps(sysctls), "FLMH_NMTRUST_TEST_OSVER": osver},
        )
        assert r_bad.returncode == 3 and "REFUSED" in r_bad.stderr, f"{sysctls}/{osver}: {r_bad.stdout}\n{r_bad.stderr}"
        assert cfg_path.read_bytes() == snap_step1
        assert not (state_dir / "nmtrust-armed").exists()

    # Proof-gate positive: on removes 3 AMFI boot-args, disables AMFIPass, writes armed marker
    good_env = {
        "FLMH_NMTRUST_TEST_SYSCTL": json.dumps({"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 42}),
        "FLMH_NMTRUST_TEST_OSVER": "26.7.3",
    }
    r_on_dry = _run(["bash", str(CTL_SH), "on", "--config", str(cfg_path), "--state-dir", str(state_dir), "--dry-run"], env=good_env)
    assert r_on_dry.returncode == 0 and "DRY-RUN (on)" in r_on_dry.stdout, r_on_dry.stdout + r_on_dry.stderr
    assert cfg_path.read_bytes() == snap_step1

    r_on = _run(["bash", str(CTL_SH), "on", "--config", str(cfg_path), "--state-dir", str(state_dir)], env=good_env)
    assert r_on.returncode == 0, r_on.stdout + r_on.stderr
    c2 = plistlib.loads(cfg_path.read_bytes())
    ba2 = c2["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split()
    for removed in ("amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0"):
        assert removed not in ba2, ba2
    amfi_entry = next(e for e in c2["Kernel"]["Add"] if e["BundlePath"] == "AMFIPass.kext")
    assert amfi_entry["Enabled"] is False
    assert (state_dir / "nmtrust-armed").is_file()
    assert not ci.check_plist(cfg_path, acpi_dir=REPO / "efi/reference/OC/ACPI", allow_missing_kext_dir=True)[0]

    # off restores all 3 AMFI boot-args, re-enables AMFIPass, clears armed marker
    r_off = _run(["bash", str(CTL_SH), "off", "--config", str(cfg_path), "--state-dir", str(state_dir)])
    assert r_off.returncode == 0, r_off.stdout + r_off.stderr
    c3 = plistlib.loads(cfg_path.read_bytes())
    ba3 = c3["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split()
    for restored in ("amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0"):
        assert restored in ba3, ba3
    amfi_entry3 = next(e for e in c3["Kernel"]["Add"] if e["BundlePath"] == "AMFIPass.kext")
    assert amfi_entry3["Enabled"] is True
    assert not (state_dir / "nmtrust-armed").exists()
    assert not ci.check_plist(cfg_path, acpi_dir=REPO / "efi/reference/OC/ACPI", allow_missing_kext_dir=True)[0]


def test_recover_watchdog(tmp: pathlib.Path) -> None:
    # Validate LaunchDaemon plist syntax & required one-shot keys
    r_lint = _run(["plutil", "-lint", str(RECOVER_PLIST)])
    assert r_lint.returncode == 0, r_lint.stdout + r_lint.stderr
    lp = plistlib.loads(RECOVER_PLIST.read_bytes())
    assert lp["Label"] == "com.flmh.nmtrust-recover"
    assert lp["RunAtLoad"] is True and lp["LaunchOnlyOnce"] is True and lp["KeepAlive"] is False

    base_cfg = plistlib.loads((REPO / "efi/reference/OC/config.plist").read_bytes())
    step2_cfg = copy.deepcopy(base_cfg)
    for e in step2_cfg["Kernel"]["Add"]:
        if e["BundlePath"] == "AMFIPass.kext":
            e["Enabled"] = False
    step2_cfg["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(
        t for t in step2_cfg["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split()
        if t not in ("amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0")
    )

    def run_rec(
        name: str,
        *,
        armed: bool,
        sysctls: dict,
        crashes: int = 0,
        cuser: str = "root",
        fuse_same: bool = False,
        bad_ctl: bool = False,
        flaky_fails: int = 0,
        ctl_retries: int = 1,
    ):
        case_dir = tmp / f"rec-{name}"
        state_dir = case_dir / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        cfg_p = case_dir / "config.plist"
        cfg_p.write_bytes(plistlib.dumps(step2_cfg, fmt=plistlib.FMT_XML, sort_keys=False))
        if armed:
            (state_dir / "nmtrust-armed").write_text("AMFIPASS=off\n", encoding="utf-8")
        if fuse_same:
            (state_dir / "nmtrust-recover-boot-uuid").write_text("BOOT-UUID-TEST\n", encoding="utf-8")
        ctl_path = CTL_SH
        if bad_ctl:
            ctl_path = case_dir / "fail-ctl.sh"
            ctl_path.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
            ctl_path.chmod(0o755)
        elif flaky_fails > 0:
            ctl_path = case_dir / "flaky-ctl.sh"
            cnt_file = case_dir / "ctl-attempts"
            ctl_path.write_text(
                f"#!/bin/bash\n"
                f"n=$(cat '{cnt_file}' 2>/dev/null || echo 0)\n"
                f"n=$((n + 1))\n"
                f"echo $n > '{cnt_file}'\n"
                f"if [ $n -le {flaky_fails} ]; then exit 1; fi\n"
                f"exec /bin/bash '{CTL_SH}' \"$@\"\n",
                encoding="utf-8",
            )
            ctl_path.chmod(0o755)
        sc = {"kern.safeboot": 0, "kern.bootsessionuuid": "BOOT-UUID-TEST"}
        sc.update(sysctls)
        env = {
            "FLMH_NMTRUST_TEST_SYSCTL": json.dumps(sc),
            "FLMH_NMTRUST_TEST_WS_CRASHES": str(crashes),
            "FLMH_NMTRUST_TEST_CONSOLE_USER": cuser,
            "FLMH_NMTRUST_HASH_WAIT_ITERS": "2",
            "FLMH_NMTRUST_HASH_POLL_SECS": "0",
            "FLMH_NMTRUST_WS_WAIT_ITERS": "3",
            "FLMH_NMTRUST_WS_POLL_SECS": "0",
            "FLMH_NMTRUST_ALLOWED_GRACE_ITERS": "2",
            "FLMH_NMTRUST_CTL_RETRIES": str(ctl_retries),
            "FLMH_NMTRUST_CTL_RETRY_SECS": "0",
            "FLMH_NMTRUST_LOG": str(case_dir / "recover.log"),
        }
        r = _run(
            ["bash", str(RECOVER_SH), "--dry-run", "--state-dir", str(state_dir), "--ctl", str(ctl_path), "--config", str(cfg_p)],
            env=env,
        )
        assert r.returncode == 0, f"{name}: recover must always exit 0: {r.stdout}\n{r.stderr}"
        return r.stdout

    # 1. Unarmed -> noop
    out = run_rec("unarmed", armed=False, sysctls={"debug.nmtrust_routed": 0})
    assert "noop: armed marker absent" in out, out

    # 2. Safe Mode -> noop
    out = run_rec("safemode", armed=True, sysctls={"kern.safeboot": 1, "debug.nmtrust_routed": 0})
    assert "Safe Mode" in out, out

    # 3. Boot-session fuse already tripped -> noop
    out = run_rec("fuse", armed=True, sysctls={"debug.nmtrust_routed": 0}, fuse_same=True)
    assert "recovery already ran" in out, out

    # 4. Healthy boot -> healthy
    out = run_rec("healthy", armed=True, sysctls={"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 10})
    assert "healthy:" in out and "TRIGGER:" not in out, out

    # 5. Trigger A1: hooks not routed
    out = run_rec("routed0", armed=True, sysctls={"debug.nmtrust_routed": 0, "debug.nmtrust_hashes": 0, "debug.nmtrust_allowed": 0})
    assert "TRIGGER: nmtrust_routed=0" in out and "owner manual reboot required" in out and "shutdown -r" not in out, out

    # 6. Trigger A2: hashes missing
    out = run_rec("hashes0", armed=True, sysctls={"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 0, "debug.nmtrust_allowed": 0})
    assert "TRIGGER: nmtrust_hashes=0" in out and "owner manual reboot required" in out and "shutdown -r" not in out, out

    # 7. Trigger B1: CDHash drift (allowed=0 after grace)
    out = run_rec("drift", armed=True, sysctls={"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 0})
    assert "TRIGGER: nmtrust_allowed=0" in out and "owner manual reboot required" in out and "shutdown -r" not in out, out

    # 8. Trigger B2: WindowServer crash loop at login screen
    out = run_rec("wscrash", armed=True, sysctls={"debug.nmtrust_routed": 2, "debug.nmtrust_hashes": 24, "debug.nmtrust_allowed": 1}, crashes=3, cuser="root")
    assert "TRIGGER: windowserver_crash_loop" in out and "owner manual reboot required" in out and "shutdown -r" not in out, out

    # 9. Loop guard: failing ctl off across all retries refuses to reboot
    out = run_rec("ctlfail", armed=True, sysctls={"debug.nmtrust_routed": 0}, bad_ctl=True, ctl_retries=3)
    assert "failed after 3 attempts" in out and "refusing to reboot" in out and "shutdown -r" not in out, out

    # 10. Early-boot mount race: ctl fails twice then succeeds on 3rd attempt
    out = run_rec("ctlretry", armed=True, sysctls={"debug.nmtrust_routed": 0}, flaky_fails=2, ctl_retries=3)
    assert "attempt 1/3 failed" in out and "attempt 2/3 failed" in out and "owner manual reboot required" in out and "shutdown -r" not in out, out


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="flmh-nmtrust-test-") as td:
        tmp = pathlib.Path(td)
        test_sync_and_drift(tmp)
        test_ctl_lifecycle(tmp)
        test_recover_watchdog(tmp)
    print("PASS: test_nmtrust.py (sync, CDHash drift, ctl Step-1/Step-2/off, recover watchdog)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
