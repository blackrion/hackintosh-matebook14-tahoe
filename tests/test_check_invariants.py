#!/usr/bin/env python3
"""Positive and negative regression tests for platform/tools/check_invariants.py."""

from __future__ import annotations

import copy
import json
import pathlib
import plistlib
import shutil
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402

import check_invariants as ci


def _write_plist(path: pathlib.Path, cfg: dict, fmt: plistlib.PlistFormat = plistlib.FMT_BINARY) -> pathlib.Path:
    path.write_bytes(plistlib.dumps(cfg, fmt=fmt))
    return path


def _expect_fail(errors: list[str], substr: str, case: str) -> None:
    assert errors, f"{case}: expected failure containing {substr!r}, got PASS"
    assert any(substr in e for e in errors), f"{case}: expected {substr!r} in {errors}"


def _make_fake_kext(kext_dir: pathlib.Path, bundle_path: str, version: str = "2.9.2", has_exec: bool = True) -> None:
    bdir = kext_dir / bundle_path
    (bdir / "Contents").mkdir(parents=True, exist_ok=True)
    plist = {"CFBundleShortVersionString": version}
    (bdir / "Contents/Info.plist").write_bytes(plistlib.dumps(plist))
    if has_exec:
        exe = bdir / "Contents/MacOS/Dummy"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"\x00")


def _build_full_kext_tree(cfg: dict, kext_dir: pathlib.Path) -> None:
    for e in cfg["Kernel"]["Add"]:
        if not e.get("Enabled"):
            continue
        bp = e["BundlePath"]
        ep = e.get("ExecutablePath", "")
        bdir = kext_dir / bp
        (bdir / "Contents").mkdir(parents=True, exist_ok=True)
        ver = (
            "2.9.2" if bp == "VoodooI2C.kext"
            else ("2.5.3" if bp == "IntelBTPatcher.kext"
                  else ("0.9.13" if bp == "BTLEAdvFixup.kext" else "1.0.0"))
        )
        info = {"CFBundleShortVersionString": ver}
        if bp == "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext":
            info["IOKitPersonalities"] = {
                "VoodooGPIOMeteorLakeP": {"IONameMatch": ["INTC105E", "INTC1083"]}
            }
        (bdir / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
        if ep:
            epath = bdir / ep
            epath.parent.mkdir(parents=True, exist_ok=True)
            # the FLMH-patched S0ixStandby is told apart from stock 0.8.2 by this marker (check_plist)
            epath.write_bytes(b"\x00s0ixl12noclkpm\x00" if bp == "S0ixStandby.kext" else b"\x00")


def main() -> int:
    # 1. Real repository passes all checks
    errs, _ = ci.check_repo(REPO)
    assert not errs, f"Real repo failed check_repo: {errs}"

    base_cfg = plistlib.loads((REPO / "efi/reference/OC/config.plist").read_bytes())
    acpi_dir = REPO / "efi/reference/OC/ACPI"

    with tempfile.TemporaryDirectory(prefix="flmh-inv-test-") as td:
        tmp = pathlib.Path(td)
        kdir = tmp / "Kexts"
        _build_full_kext_tree(base_cfg, kdir)

        # 2. Valid config with kext-dir & acpi-dir passes (XML format explicitly exercised)
        p_ok = _write_plist(tmp / "ok.plist", base_cfg, fmt=plistlib.FMT_XML)
        errs, _ = ci.check_plist(p_ok, acpi_dir=acpi_dir, kext_dir=kdir)
        assert not errs, f"Valid config rejected: {errs}"

        # 3. WriteFlash=True rejected
        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["WriteFlash"] = True
        _expect_fail(ci.check_plist(_write_plist(tmp / "wf.plist", c))[0], "WriteFlash", "WriteFlash=True")

        # 3b. Missing/wrong NVRAM UIScale rejected for every config
        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["Add"][ci.NVRAM_APPLE_UI_GUID]["UIScale"] = b"\x01"
        p_uiscale = _write_plist(tmp / "uiscale.plist", c)
        _expect_fail(ci.check_plist(p_uiscale)[0], "UIScale", "wrong UIScale")
        # Phase 2: there is no legacy-golden bypass any more; the UIScale rule applies to every config.

        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["Delete"][ci.NVRAM_APPLE_UI_GUID].remove("UIScale")
        _expect_fail(ci.check_plist(_write_plist(tmp / "uiscale-del.plist", c))[0], "UIScale", "missing UIScale Delete")

        # 4. Non-ASCII Comment rejected
        c = copy.deepcopy(base_cfg)
        c["Kernel"]["Add"][0]["Comment"] = "Lilu \u2014 bad dash"
        _expect_fail(ci.check_plist(_write_plist(tmp / "ascii.plist", c))[0], "Non-ASCII", "non-ASCII comment")

        # 5. Banned kexts (CpuTopologyRebuild, ForbiddenItlwm) and banned boot-arg (-ctrfixcnt) rejected
        for banned_k in ("CpuTopologyRebuild.kext", "ForbiddenItlwm.kext"):
            c = copy.deepcopy(base_cfg)
            c["Kernel"]["Add"].append({"BundlePath": banned_k, "Enabled": True, "ExecutablePath": "", "PlistPath": "Contents/Info.plist"})
            _expect_fail(ci.check_plist(_write_plist(tmp / f"{banned_k}.plist", c), max_kexts=30)[0], banned_k, banned_k)
        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] += " -ctrfixcnt"
        _expect_fail(ci.check_plist(_write_plist(tmp / "arg-ctrfixcnt.plist", c))[0], "-ctrfixcnt", "-ctrfixcnt")

        # 6. BTLEAdvFixup / IntelBTPatcher invariants: mutual exclusion, load order, -btleadv, min version
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] == "IntelBTPatcher.kext":
                e["Enabled"] = True
        _expect_fail(ci.check_plist(_write_plist(tmp / "bt-both.plist", c), max_kexts=30)[0], "mutually exclusive", "BTLEAdvFixup + IntelBTPatcher")

        c = copy.deepcopy(base_cfg)
        kadd = c["Kernel"]["Add"]
        i_btf = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "BlueToolFixup.kext")
        i_adv = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "BTLEAdvFixup.kext")
        kadd[i_btf], kadd[i_adv] = kadd[i_adv], kadd[i_btf]
        _expect_fail(ci.check_plist(_write_plist(tmp / "bt-order.plist", c))[0], "after BlueToolFixup", "BTLEAdvFixup order")

        bad_kdir = tmp / "KextsOldBTLA"
        shutil.copytree(kdir, bad_kdir)
        (bad_kdir / "BTLEAdvFixup.kext/Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "0.9.12"}))
        _expect_fail(ci.check_plist(p_ok, kext_dir=bad_kdir)[0], "< 0.9.13", "old BTLEAdvFixup")

        # Rollback path: IntelBTPatcher enabled (BTLEAdvFixup disabled) rejects < 2.5.3 and rejects -btleadv
        c_rb = copy.deepcopy(base_cfg)
        for e in c_rb["Kernel"]["Add"]:
            if e["BundlePath"] == "IntelBTPatcher.kext":
                e["Enabled"] = True
            elif e["BundlePath"] == "BTLEAdvFixup.kext":
                e["Enabled"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "bt-rb-arg.plist", c_rb))[0], "-btleadv", "IntelBTPatcher with -btleadv")
        c_rb["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(
            t for t in c_rb["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split() if not t.startswith("-btleadv")
        )
        p_rb = _write_plist(tmp / "bt-rb.plist", c_rb)
        rb_kdir = tmp / "KextsOldBTP"
        shutil.copytree(kdir, rb_kdir)
        (rb_kdir / "IntelBTPatcher.kext/Contents/MacOS").mkdir(parents=True, exist_ok=True)
        (rb_kdir / "IntelBTPatcher.kext/Contents/MacOS/IntelBTPatcher").write_bytes(b"\x00")
        (rb_kdir / "IntelBTPatcher.kext/Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "2.4.0"}))
        _expect_fail(ci.check_plist(p_rb, kext_dir=rb_kdir)[0], "< 2.5.3", "old IntelBTPatcher")

        # 7. VoodooI2C invariants: order, dup VoodooInput, missing -vi2c-force-polling, missing SSDT-FTSC-OFF, version < 2.9.2
        c = copy.deepcopy(base_cfg)
        kadd = c["Kernel"]["Add"]
        i_v2c = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "VoodooI2C.kext")
        i_hid = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "VoodooI2CHID.kext")
        kadd[i_v2c], kadd[i_hid] = kadd[i_hid], kadd[i_v2c]
        _expect_fail(ci.check_plist(_write_plist(tmp / "v2c-order.plist", c))[0], "load order", "v2c order")

        c = copy.deepcopy(base_cfg)
        c["Kernel"]["Add"].append({"BundlePath": "VoodooI2C.kext/Contents/PlugIns/VoodooInput.kext", "Enabled": True, "ExecutablePath": "", "PlistPath": "Contents/Info.plist"})
        _expect_fail(ci.check_plist(_write_plist(tmp / "v2c-dup.plist", c), max_kexts=30)[0], "exactly 1 enabled VoodooInput", "dup VoodooInput")

        c = copy.deepcopy(base_cfg)
        ba = c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"]
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(t for t in ba.split() if t != "-vi2c-force-polling")
        # Without acpi_dir (no GpioInt proof), missing -vi2c-force-polling must fail
        _expect_fail(ci.check_plist(_write_plist(tmp / "v2c-poll.plist", c))[0], "-vi2c-force-polling", "missing polling arg")
        # With acpi_dir GpioInt but kext_dir=None, native IRQ must fail closed unless allow_missing_kext_dir=True (Issue #1)
        p_nomtl = _write_plist(tmp / "v2c-nomtlgpio.plist", c)
        _expect_fail(
            ci.check_plist(p_nomtl, acpi_dir=acpi_dir, kext_dir=None)[0],
            "-vi2c-force-polling",
            "missing kext_dir without polling arg",
        )
        assert not ci.check_plist(p_nomtl, acpi_dir=acpi_dir, kext_dir=None, allow_missing_kext_dir=True)[0]
        # With acpi_dir GpioInt + INTC1083 Info.plist but missing VoodooGPIO executable, must fail closed
        noexec_kdir = tmp / "KextsNoGpioExec"
        shutil.copytree(kdir, noexec_kdir)
        (noexec_kdir / "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext/Contents/MacOS/VoodooGPIO").unlink()
        _expect_fail(
            ci.check_plist(p_nomtl, acpi_dir=acpi_dir, kext_dir=noexec_kdir)[0],
            "-vi2c-force-polling",
            "missing VoodooGPIO binary without polling arg",
        )
        # With corrupted GpioInt pin (0x0049 -> 0x0048) in SSDT-TPDX.aml, must fail closed
        bad_pin_acpi = tmp / "ACPIBadPin"
        shutil.copytree(acpi_dir, bad_pin_acpi)
        tpdx_raw = bytearray((bad_pin_acpi / "SSDT-TPDX.aml").read_bytes())
        pin_pos = tpdx_raw.find(b"\x49\x00\\_SB.GPI0")
        assert pin_pos != -1
        tpdx_raw[pin_pos] = 0x48
        tpdx_raw[9] = (tpdx_raw[9] + 1) & 0xFF  # keep ACPI table checksum valid
        (bad_pin_acpi / "SSDT-TPDX.aml").write_bytes(bytes(tpdx_raw))
        _expect_fail(
            ci.check_plist(p_nomtl, acpi_dir=bad_pin_acpi, kext_dir=kdir)[0],
            "-vi2c-force-polling",
            "wrong GpioInt pin without polling arg",
        )
        # With explicit -vi2c-force-polling boot-arg, kext_dir=None is allowed
        c_poll = copy.deepcopy(base_cfg)
        c_poll["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] += " -vi2c-force-polling"
        assert not ci.check_plist(_write_plist(tmp / "v2c-with-poll.plist", c_poll))[0]
        # With acpi_dir GpioInt but stock VoodooGPIO lacking INTC1083, missing -vi2c-force-polling must fail
        bad_gpio_kdir = tmp / "KextsNoMtlGpio"
        shutil.copytree(kdir, bad_gpio_kdir)
        (bad_gpio_kdir / "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext/Contents/Info.plist").write_bytes(
            plistlib.dumps({"CFBundleShortVersionString": "1.1"})
        )
        _expect_fail(
            ci.check_plist(p_nomtl, acpi_dir=acpi_dir, kext_dir=bad_gpio_kdir)[0],
            "-vi2c-force-polling",
            "missing INTC1083 without polling arg",
        )

        c = copy.deepcopy(base_cfg)
        for a in c["ACPI"]["Add"]:
            if a["Path"] == "SSDT-FTSC-OFF.aml":
                a["Enabled"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "v2c-ssdt.plist", c))[0], "SSDT-FTSC-OFF.aml", "missing SSDT-FTSC-OFF")

        bad_v2c_kdir = tmp / "KextsOldV2C"
        shutil.copytree(kdir, bad_v2c_kdir)
        (bad_v2c_kdir / "VoodooI2C.kext/Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "2.9.1"}))
        _expect_fail(ci.check_plist(p_ok, kext_dir=bad_v2c_kdir)[0], "< 2.9.2", "old VoodooI2C")

        # 8. Core kext disabled (without xegfx.s0ix_pm=1) & missing xegfx.nvram_trace=0 & kext budget exceeded
        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(
            t for t in c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split() if t != "xegfx.s0ix_pm=1"
        )
        for k in c["Kernel"]["Add"]:
            if k["BundlePath"] == "UEFIGraphicsFB.kext":
                k["Enabled"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "no-fb.plist", c), acpi_dir=acpi_dir, kext_dir=kdir)[0], "UEFIGraphicsFB.kext", "disabled UEFIGraphicsFB")

        # 8b. Under xegfx.s0ix_pm=1 (S0ix KMS EFI), UEFIGraphicsFB.kext MUST be disabled (fWsWait fix)
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] += " xegfx.s0ix_pm=1"
        errs_s0ix_ok, _ = ci.check_plist(_write_plist(tmp / "s0ix-no-fb.plist", c), acpi_dir=acpi_dir, kext_dir=kdir)
        assert not errs_s0ix_ok, f"s0ix_pm=1 with UEFIGraphicsFB disabled failed: {errs_s0ix_ok}"
        c_bad_s0ix = copy.deepcopy(c)
        for k in c_bad_s0ix["Kernel"]["Add"]:
            if k["BundlePath"] == "UEFIGraphicsFB.kext":
                k["Enabled"] = True
        _expect_fail(ci.check_plist(_write_plist(tmp / "s0ix-with-fb.plist", c_bad_s0ix), acpi_dir=acpi_dir, kext_dir=kdir)[0], "fWsWait=1", "s0ix_pm=1 with UEFIGraphicsFB enabled")

        # 8c. -s0ixd3 / -s0ixl12noclkpm need the FLMH-patched S0ixStandby enabled (stock 0.8.2 D3s SimpleHDA)
        c_d3 = copy.deepcopy(base_cfg)
        ba = c_d3["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]
        if "-s0ixd3" not in ba["boot-args"].split():
            ba["boot-args"] += " -s0ixd3"
        stock_kdir = tmp / "Kexts-stock-s0ix"
        _build_full_kext_tree(c_d3, stock_kdir)
        (stock_kdir / "S0ixStandby.kext/Contents/MacOS/S0ixStandby").write_bytes(b"\x00stock\x00")
        _expect_fail(ci.check_plist(_write_plist(tmp / "d3-stock.plist", c_d3), acpi_dir=acpi_dir, kext_dir=stock_kdir)[0],
                     "stock S0ixStandby", "-s0ixd3 with stock S0ixStandby")
        for k in c_d3["Kernel"]["Add"]:
            if k["BundlePath"] == "S0ixStandby.kext":
                k["Enabled"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "d3-nokext.plist", c_d3))[0],
                     "need an enabled S0ixStandby.kext", "-s0ixd3 without S0ixStandby")

        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].replace("xegfx.nvram_trace=0", "")
        _expect_fail(ci.check_plist(_write_plist(tmp / "no-nvram.plist", c))[0], "xegfx.nvram_trace=0", "missing nvram_trace=0")
        _expect_fail(ci.check_plist(p_ok, max_kexts=10)[0], "budget exceeded", "max_kexts")

        # 9. MADT bad checksum & non-ascending APIC IDs rejected
        bad_acpi = tmp / "ACPI"
        shutil.copytree(acpi_dir, bad_acpi)
        madt = bytearray((bad_acpi / "APIC-FLMH-BSP0.aml").read_bytes())
        madt[47] = 16  # flip slot 0 BSP from 32 -> 16
        (bad_acpi / "APIC-FLMH-BSP0.aml").write_bytes(bytes(madt))
        errs, _ = ci.check_plist(p_ok, acpi_dir=bad_acpi)
        _expect_fail(errs, "checksum mismatch", "MADT bad checksum")
        _expect_fail(errs, "BSP apic_id=16 != 32", "MADT bad BSP")

        # 10. nvmtl-allow.txt unsafe wildcards, rules-after-wildcard, missing required entry, and live drift rejected
        good_allow = tmp / "good-allow.txt"
        good_allow.write_bytes((REPO / "subsystems/security/nvmtl-allow.txt").read_bytes())
        assert not ci.check_nvmtl_allow(good_allow, live_path=good_allow)[0]

        for bad_wild in ("-*", "!Foo*", "Bar*"):
            wild_allow = tmp / f"wild-{abs(hash(bad_wild))}.txt"
            wild_allow.write_text(good_allow.read_text().replace("\n*\n", f"\n{bad_wild}\n"), encoding="utf-8")
            _expect_fail(ci.check_nvmtl_allow(wild_allow)[0], "Wildcard", f"nvmtl wildcard {bad_wild}")

        early_wild = tmp / "early-wild-allow.txt"
        early_wild.write_text("*\n" + good_allow.read_text().replace("\n*\n", "\n"), encoding="utf-8")
        _expect_fail(ci.check_nvmtl_allow(early_wild)[0], "after catch-all wildcard", "wildcard before deny/!WindowServer")

        late_deny = tmp / "late-deny-allow.txt"
        late_deny.write_text(good_allow.read_text() + "-LateDaemon\n", encoding="utf-8")
        _expect_fail(ci.check_nvmtl_allow(late_deny)[0], "after catch-all wildcard", "deny after *")

        no_dock = tmp / "nodock-allow.txt"
        no_dock.write_text(good_allow.read_text().replace("-Dock\n", ""), encoding="utf-8")
        _expect_fail(ci.check_nvmtl_allow(no_dock)[0], "-Dock", "missing -Dock")
        _expect_fail(ci.check_nvmtl_allow(good_allow, live_path=no_dock)[0], "differs", "live allow drift")

        # 11. AuxKC exact 4 WTL kexts passes; missing XeGfxDisplay or XeGfx in /Library/Extensions or AuxKC rejected
        ext_ok = tmp / "ExtOK"
        ext_ok.mkdir()
        good_km = (
            "org.watchthelight.XeGfxAGDC\t0.1\t/Library/Extensions/XeGfxAGDC.kext\n"
            "org.watchthelight.XeGfxAccel\t0.1\t/Library/Extensions/XeGfxAccel.kext\n"
            "org.watchthelight.XeGfxDisplay\t0.5\t/Library/Extensions/XeGfxDisplay.kext\n"
            "org.watchthelight.XeGfxIntelFB\t0.10.9\t/Library/Extensions/XeGfxIntelFB.kext\n"
            "com.apple.driver.AppleMobileDevice\t4.0\t/Library/Apple/System/Library/Extensions/AppleMobileDevice.kext\n"
        )
        assert not ci.check_auxkc(ext_dir=ext_ok, kmutil_out=good_km)[0]
        _expect_fail(ci.check_auxkc(ext_dir=ext_ok, kmutil_out=good_km.replace("org.watchthelight.XeGfxDisplay\t0.5\t/Library/Extensions/XeGfxDisplay.kext\n", ""))[0], "mismatch", "missing XeGfxDisplay in AuxKC")
        _expect_fail(ci.check_auxkc(ext_dir=ext_ok, kmutil_out=good_km + "org.watchthelight.XeGfx\t0.0.44\n")[0], "NEVER", "XeGfx in AuxKC")
        (ext_ok / "XeGfx.kext").mkdir()
        _expect_fail(ci.check_auxkc(ext_dir=ext_ok, kmutil_out=good_km)[0], "XeGfx.kext", "XeGfx in /Library/Extensions")

        # 12. Static repo checks: disk0s1, spindump, hardcoded path, legacy archive, Gen3 TX regression
        fake_repo = tmp / "fake_repo"
        (fake_repo / "efi/reference/OC/ACPI").mkdir(parents=True)
        shutil.copy(REPO / "efi/reference/OC/config.plist", fake_repo / "efi/reference/OC/config.plist")
        for f in (REPO / "efi/reference/OC/ACPI").glob("*.aml"):
            shutil.copy(f, fake_repo / "efi/reference/OC/ACPI" / f.name)
        (fake_repo / "platform/tools").mkdir(parents=True)
        (fake_repo / "subsystems/security").mkdir(parents=True)
        shutil.copy(REPO / "subsystems/security/nvmtl-allow.txt", fake_repo / "subsystems/security/nvmtl-allow.txt")
        (fake_repo / "platform/tools/bad.sh").write_text(
            "#!/bin/bash\n# comment about disk0s1 and spindump is fine\ndiskutil mount disk0s1\nspindump 1\necho /Us" + "ers/alice\n",
            encoding="utf-8",
        )
        (fake_repo / "subsystems/wireless/patches").mkdir(parents=True)
        (fake_repo / "subsystems/wireless/patches/tahoe-ax201.patch").write_text(
            "+int getTxQueueSize() { return 256; }\n+idx = ring->cur % ring_count;\n",
            encoding="utf-8",
        )
        (fake_repo / "BTLEAdvFixup-0.9.9-Tahoe.zip").write_bytes(b"x")
        r_errs, _ = ci.check_repo(fake_repo)
        _expect_fail(r_errs, "disk0s1", "executable disk0s1")
        _expect_fail(r_errs, "spindump", "executable spindump")
        _expect_fail(r_errs, "hardcoded user path", "hardcoded /Users")
        _expect_fail(r_errs, "ring->cur % ring_count", "Gen3 ring wrap regression")
        _expect_fail(r_errs, "getTxQueueSize()=256", "Gen3 tx queue regression")
        _expect_fail(r_errs, "BTLEAdvFixup-0.9.9-Tahoe.zip", "legacy archive in repo")

        # 13. Vendor legacy archive rejection
        fake_vendor = tmp / "vendor"
        (fake_vendor / "legacy").mkdir(parents=True)
        (fake_vendor / "legacy/ForbiddenItlwm-0.7.0-beta.1-Tahoe.zip").write_bytes(b"x")
        _expect_fail(ci.check_vendor(fake_vendor)[0], "ForbiddenItlwm", "vendor legacy archive")

        # 14. Required KMS/Wi-Fi boot-args enforced & dead pre-KMS/polling boot-args rejected
        ba = base_cfg["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"]
        for req_arg in ci.REQUIRED_BOOT_ARGS_PRESENT:
            c = copy.deepcopy(base_cfg)
            c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(t for t in ba.split() if t != req_arg)
            p_missing = _write_plist(tmp / f"no-{req_arg.replace('=', '_')}.plist", c)
            _expect_fail(ci.check_plist(p_missing)[0], req_arg, f"missing {req_arg}")

        c = copy.deepcopy(base_cfg)
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(t for t in ba.split() if t != "-xedisp=1")
        p_noxedisp = _write_plist(tmp / "no-xedisp.plist", c)
        _expect_fail(ci.check_plist(p_noxedisp, acpi_dir=acpi_dir, kext_dir=kdir)[0], "-xedisp=1", "missing -xedisp=1 boot-arg")
        _expect_fail(ci.check_plist(p_noxedisp, acpi_dir=acpi_dir, kext_dir=kdir)[0], "-xedisp=1", "no legacy-golden exemption")

        for dead_tok in ("xegfxagdc_fbcapex=1", "xegfxaccel_gpufb=1", "xegfx_gt_min=1200", "vi2c-idle-ms=100"):
            c = copy.deepcopy(base_cfg)
            c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = ba + f" {dead_tok}"
            p_dead = _write_plist(tmp / f"dead-{dead_tok.replace('=', '_')}.plist", c)
            _expect_fail(ci.check_plist(p_dead, acpi_dir=acpi_dir, kext_dir=kdir)[0], dead_tok, f"dead boot-arg {dead_tok}")
            _expect_fail(ci.check_plist(p_dead, acpi_dir=acpi_dir, kext_dir=kdir)[0], dead_tok, "no legacy-golden exemption")

        scaler_patch = tmp / "diy-scaler.patch"
        scaler_patch.write_text(
            "+// comment mentioning PS_CTRL is fine\n+writel(PS_WIN_SZ, size);\n",
            encoding="utf-8",
        )
        sc_errs: list[str] = []
        ci._check_patch_hacks(scaler_patch, sc_errs)
        _expect_fail(sc_errs, "PS_WIN_SZ", "DIY scaler register in patch")
        assert not any("PS_CTRL" in e for e in sc_errs), f"comment false positive: {sc_errs}"

        nvmtl_patch = tmp / "nvmtl-bad.patch"
        nvmtl_patch.write_text("+ctx->_optShadow = true;\n", encoding="utf-8")
        nv_errs: list[str] = []
        ci._check_patch_hacks(nvmtl_patch, nv_errs)
        _expect_fail(nv_errs, "_optShadow", "excluded NVMTL experiment in patch")

        # 15. AGENTS.md anti-gutting gate: tiny/gutted doc rejected, red-line anchors required
        gutted = tmp / "AGENTS.md"
        gutted.write_text("# AGENTS.md\n\nHackintosh repo.\n", encoding="utf-8")
        _expect_fail(ci.check_agents_doc(gutted)[0], "suspiciously small", "gutted AGENTS.md")
        no_redline = tmp / "AGENTS-big.md"
        no_redline.write_text("# AGENTS.md\n\n" + "hardware notes. " * 200, encoding="utf-8")
        _expect_fail(ci.check_agents_doc(no_redline)[0], "anchor", "AGENTS.md missing red-line anchors")

        # 16. Public-repo privacy gate: non-zero SMBIOS, tokens, private keys, Notion links, real MACs rejected
        assert not ci.check_public_privacy(REPO / "efi/reference/OC/config.plist")[0]
        for field, bad_val in (
            ("MLB", "C02FAKE0000000001"),
            ("SystemSerialNumber", "C02FAKESER01"),
            ("SystemUUID", "11111111-2222-3333-4444-555555555555"),
            ("ROM", b"\x12\x34\x56\x78\x9a\xbc"),
        ):
            c = copy.deepcopy(base_cfg)
            c["PlatformInfo"]["Generic"][field] = bad_val
            _expect_fail(ci.check_public_privacy(_write_plist(tmp / f"smbios-{field}.plist", c))[0], field, f"non-zero {field}")

        leak_repo = tmp / "leak_repo"
        (leak_repo / "efi/reference/OC/ACPI").mkdir(parents=True)
        shutil.copy(REPO / "efi/reference/OC/config.plist", leak_repo / "efi/reference/OC/config.plist")
        for f in (REPO / "efi/reference/OC/ACPI").glob("*.aml"):
            shutil.copy(f, leak_repo / "efi/reference/OC/ACPI" / f.name)
        (leak_repo / "subsystems/security").mkdir(parents=True)
        shutil.copy(REPO / "subsystems/security/nvmtl-allow.txt", leak_repo / "subsystems/security/nvmtl-allow.txt")
        shutil.copy(REPO / "AGENTS.md", leak_repo / "AGENTS.md")
        (leak_repo / "subsystems/wireless/patches").mkdir(parents=True)
        shutil.copy(REPO / "subsystems/wireless/patches/tahoe-ax201.patch", leak_repo / "subsystems/wireless/patches/tahoe-ax201.patch")
        (leak_repo / "notes.md").write_text(
            "tok=" + "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2\n"
            + "-----BEG" + "IN OPENSSH PRIVATE KEY-----\n"
            + "https://app.not" + "ion.com/p/deadbeef\n"
            + "mac=" + "aa:bb:cc" + ":dd:ee:01\n",
            encoding="utf-8",
        )
        (leak_repo / "flmh").write_bytes(b"# extensionless CLI\r\n")
        lk_errs, _ = ci.check_repo(leak_repo)
        _expect_fail(lk_errs, "CR byte in flmh", "extensionless CLI must be scanned")
        _expect_fail(lk_errs, "GitHub token", "leaked GitHub token")
        _expect_fail(lk_errs, "private key header", "leaked private key")
        _expect_fail(lk_errs, "private Notion link", "leaked Notion link")
        _expect_fail(lk_errs, "hardware MAC", "leaked MAC address")

        # 17. SimpleHDA invariants: mutual exclusion with VoodooHDA_BL, Lilu load order, DisableLinkeditJettison
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] in ("SimpleHDA.kext", "VoodooHDA_BL.kext"):
                e["Enabled"] = True
        _expect_fail(ci.check_plist(_write_plist(tmp / "shda-dup.plist", c), max_kexts=30)[0], "mutually exclusive", "SimpleHDA + VoodooHDA_BL")

        c = copy.deepcopy(base_cfg)
        kadd = c["Kernel"]["Add"]
        i_lilu = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "Lilu.kext")
        i_shda = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "SimpleHDA.kext")
        kadd[i_lilu], kadd[i_shda] = kadd[i_shda], kadd[i_lilu]
        _expect_fail(ci.check_plist(_write_plist(tmp / "shda-order.plist", c))[0], "load after Lilu.kext", "SimpleHDA before Lilu")

        c = copy.deepcopy(base_cfg)
        c["Kernel"]["Quirks"]["DisableLinkeditJettison"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "shda-quirk.plist", c))[0], "DisableLinkeditJettison", "SimpleHDA without DisableLinkeditJettison")

        # 18. NMTrust invariants: order right after Lilu, MinKernel=25.0.0, Step-1/Step-2 AMFI rules, drift gate
        # Misplaced NMTrust (moved to end) rejected
        c = copy.deepcopy(base_cfg)
        kadd = c["Kernel"]["Add"]
        i_nm = next(i for i, x in enumerate(kadd) if x["BundlePath"] == "NMTrust.kext")
        kadd.append(kadd.pop(i_nm))
        _expect_fail(ci.check_plist(_write_plist(tmp / "nm-order.plist", c))[0], "immediately after Lilu.kext", "NMTrust order")

        # Wrong MinKernel rejected
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] == "NMTrust.kext":
                e["MinKernel"] = "24.0.0"
        _expect_fail(ci.check_plist(_write_plist(tmp / "nm-mink.plist", c))[0], "MinKernel='25.0.0'", "NMTrust MinKernel")

        # Disabling both AMFIPass and NMTrust rejected
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] in ("AMFIPass.kext", "NMTrust.kext"):
                e["Enabled"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "no-amfi-trust.plist", c))[0], "AMFI trust kext", "neither AMFIPass nor NMTrust")

        # Step-2 config (NMTrust on, AMFIPass off, AMFI boot-args removed) passes
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] == "AMFIPass.kext":
                e["Enabled"] = False
        ba_step2 = " ".join(
            t for t in c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split()
            if t not in ("amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0")
        )
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = ba_step2
        assert not ci.check_plist(_write_plist(tmp / "nm-step2-ok.plist", c), acpi_dir=acpi_dir, kext_dir=kdir)[0]

        # Step-2 config retaining amfi=0x80 rejected
        c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = ba_step2 + " amfi=0x80"
        _expect_fail(ci.check_plist(_write_plist(tmp / "nm-step2-bad.plist", c))[0], "must not retain AMFI-disable boot-arg", "Step-2 lingering amfi")

        # Step-1 proof config (NMTrust on, AMFIPass on) still passes
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] in ("NMTrust.kext", "AMFIPass.kext"):
                e["Enabled"] = True
        _build_full_kext_tree(c, kdir)
        assert not ci.check_plist(_write_plist(tmp / "nm-step1-ok.plist", c), acpi_dir=acpi_dir, kext_dir=kdir)[0]

        # Legacy AMFIPass-only config (NMTrust disabled, AMFIPass enabled) still passes
        c = copy.deepcopy(base_cfg)
        for e in c["Kernel"]["Add"]:
            if e["BundlePath"] == "NMTrust.kext":
                e["Enabled"] = False
            elif e["BundlePath"] == "AMFIPass.kext":
                e["Enabled"] = True
        assert not ci.check_plist(_write_plist(tmp / "amfi-legacy-ok.plist", c), acpi_dir=acpi_dir, kext_dir=kdir)[0]

        # 19. Architecture manifest v2 invariants: real repo passes; orphan patches, missing patch/component, wrong binding/SHA drift, kext drift rejected
        man_errs, man_sum = ci.check_manifest(REPO)
        assert not man_errs, f"Real repo failed check_manifest: {man_errs}"
        assert "v2:" in man_sum and "manifest-driven" in man_sum, f"Unexpected manifest summary: {man_sum}"

        m_repo = tmp / "manifest_repo"
        (m_repo / "subsystems/display-kms/patches/kernel").mkdir(parents=True)
        (m_repo / "subsystems/graphics-metal/patches").mkdir(parents=True)
        (m_repo / "subsystems/wireless/patches").mkdir(parents=True)
        (m_repo / "efi/reference/OC").mkdir(parents=True)
        (m_repo / "platform").mkdir(parents=True)
        (m_repo / "platform/tools").mkdir(parents=True)
        shutil.copy(REPO / "platform/architecture.md", m_repo / "platform/architecture.md")
        shutil.copy(REPO / "efi/reference/OC/config.plist", m_repo / "efi/reference/OC/config.plist")
        shutil.copy(REPO / "subsystems/graphics-metal/build_libdrm_flmh.py", m_repo / "subsystems/graphics-metal/build_libdrm_flmh.py")
        shutil.copy(REPO / "subsystems/display-kms/patches/kernel/xegfx-kms-shmem-multipage-and-lowmem.patch", m_repo / "subsystems/display-kms/patches/kernel/xegfx-kms-shmem-multipage-and-lowmem.patch")
        for f in ("_lib.sh", "_ci_lib.py", "macos-dev.sh", "check_invariants.py"):
            shutil.copy(REPO / "platform/tools" / f, m_repo / "platform/tools" / f)
        slices_dir = m_repo / "subsystems/display-kms/patches/slices"
        slices_dir.mkdir(parents=True)
        fixture_slices = []
        for i in range(1, 10):
            rel = f"subsystems/display-kms/patches/slices/{i:02d}-fixture.patch"
            (m_repo / rel).write_text("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", encoding="utf-8")
            fixture_slices.append({"id": f"{i:02d}-fixture", "files": [rel], "routes": ["kms_core"]})
        m_base = json.loads((REPO / "platform/manifest.json").read_text(encoding="utf-8"))
        # Restrict fixture to a minimal valid v2 subset pointing at files copied into m_repo
        m_min = {
            "schema_version": 2,
            "platform": m_base["platform"],
            "layers": m_base["layers"],
            "upstreams": {
                "libdrm": {
                    "repo": "mesa/drm",
                    "url": "https://gitlab.freedesktop.org/mesa/libdrm.git",
                    "rev": m_base["upstreams"]["libdrm"]["rev"],
                    "builder_pins": [{"file": "subsystems/graphics-metal/build_libdrm_flmh.py", "var": "DRM_REV"}],
                }
            },
            "patches": {
                "kms_core": ["subsystems/display-kms/patches/kernel/xegfx-kms-shmem-multipage-and-lowmem.patch"]
                            + [s["files"][0] for s in fixture_slices],
            },
            "patch_slices": fixture_slices,
            "components": {
                "active_builders": {"libdrm": {"layer": "L2", "script": "subsystems/graphics-metal/build_libdrm_flmh.py"}},
                "legacy_rollback_builders": {},
                "active_ops": ["platform/tools/_lib.sh", "platform/tools/macos-dev.sh"],
                "legacy_rollback_ops": [],
            },
            "opencore": m_base["opencore"],
        }
        (m_repo / "platform/manifest.json").write_text(json.dumps(m_min, indent=2) + "\n", encoding="utf-8")
        assert not ci.check_manifest(m_repo)[0], f"Minimal manifest v2 fixture failed: {ci.check_manifest(m_repo)[0]}"

        # Orphan patch under display-kms, graphics-metal, and wireless patch roots all rejected
        for rel_orphan in (
            "subsystems/display-kms/patches/orphan-unused.patch",
            "subsystems/graphics-metal/patches/orphan-mesa.patch",
            "subsystems/wireless/patches/orphan-wifi.patch",
        ):
            orphan = m_repo / rel_orphan
            orphan.write_text("--- a/x\n+++ b/x\n", encoding="utf-8")
            _expect_fail(ci.check_manifest(m_repo)[0], "orphan patch", f"manifest orphan patch {rel_orphan}")
            orphan.unlink()

        # Missing patch rejected
        m_bad = copy.deepcopy(m_min)
        m_bad["patches"]["kms_core"].append("subsystems/display-kms/patches/does-not-exist.patch")
        (m_repo / "platform/manifest.json").write_text(json.dumps(m_bad, indent=2) + "\n", encoding="utf-8")
        _expect_fail(ci.check_manifest(m_repo)[0], "missing patch", "manifest missing patch")

        # Wrong manifest_upstream key binding rejected
        m_bad = copy.deepcopy(m_min)
        m_bad["upstreams"]["libdrm_renamed"] = m_bad["upstreams"].pop("libdrm")
        (m_repo / "platform/manifest.json").write_text(json.dumps(m_bad, indent=2) + "\n", encoding="utf-8")
        _expect_fail(ci.check_manifest(m_repo)[0], "wrong upstream key", "manifest wrong upstream key")

        # Literal builder SHA drift rejected
        (m_repo / "subsystems/graphics-metal/build_literal_dummy.py").write_text('DUMMY_REV = "1111111111111111111111111111111111111111"\n', encoding="utf-8")
        m_bad = copy.deepcopy(m_min)
        m_bad["upstreams"]["dummy"] = {
            "repo": "x/y",
            "rev": "0" * 40,
            "builder_pins": [{"file": "subsystems/graphics-metal/build_literal_dummy.py", "var": "DUMMY_REV"}],
        }
        (m_repo / "platform/manifest.json").write_text(json.dumps(m_bad, indent=2) + "\n", encoding="utf-8")
        _expect_fail(ci.check_manifest(m_repo)[0], "SHA drift", "manifest literal SHA drift")

        # Missing declared component script rejected
        m_bad = copy.deepcopy(m_min)
        m_bad["components"]["active_ops"].append("macos/does-not-exist.sh")
        (m_repo / "platform/manifest.json").write_text(json.dumps(m_bad, indent=2) + "\n", encoding="utf-8")
        _expect_fail(ci.check_manifest(m_repo)[0], "missing ops script", "manifest missing component script")

        # OpenCore kext drift rejected
        m_bad = copy.deepcopy(m_min)
        m_bad["opencore"]["kexts_active"] = m_bad["opencore"]["kexts_active"][:-1]
        (m_repo / "platform/manifest.json").write_text(json.dumps(m_bad, indent=2) + "\n", encoding="utf-8")
        _expect_fail(ci.check_manifest(m_repo)[0], "kexts_active drifts", "manifest kext drift")

    print("PASS: check_invariants.py positive + negative regression tests (19 groups)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
