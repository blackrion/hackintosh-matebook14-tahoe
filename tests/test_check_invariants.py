#!/usr/bin/env python3
"""Positive and negative regression tests for platform/tools/check_invariants.py."""

from __future__ import annotations

import copy
import json
import pathlib
import plistlib
import shutil
import tempfile

from _paths import REPO

import check_invariants as ci

def _write_plist(path: pathlib.Path, cfg: dict, fmt: plistlib.PlistFormat = plistlib.FMT_BINARY) -> pathlib.Path:
    path.write_bytes(plistlib.dumps(cfg, fmt=fmt))
    return path

def _expect_fail(errors: list[str], substr: str, case: str) -> None:
    assert errors, f"{case}: expected failure containing {substr!r}, got PASS"
    assert any(substr in e for e in errors), f"{case}: expected {substr!r} in {errors}"

def _check_policy_stages(path: pathlib.Path) -> None:
    browser = ["-Safari", "-com.apple.WebKit.GPU", "-com.apple.WebKit.WebContent"]
    core = ["-VTDecoderXPCService", "-VTEncoderXPCService", "-iconservicesagent", "-iconservicesd", "-Dock"]
    last = core + ["-SecurityAgent", "-alma-ocr", "-photoanalysisd"]
    armed = ["!WindowServer", "!loginwindow", "!Terminal", "!WallpaperAgent",
             "!WallpaperImageExtension", "!WallpaperVideoExtension"]
    # Freeze the original cohort so later production retirements do not shrink test coverage.
    group_b = [
        "-com.apple.SafariPlatformSupport.Helper", "-mediaanalysisd", "-avconferenced", "-wpscloudsvr",
        "-ThemeWidgetControlViewService", "-TextInputMenuAgent", "-TextInputSwitcher",
        "-CursorUIViewService", "-AccessibilityUIServer", "-UserNotificationCenter",
        "-CoreServicesUIAgent", "-universalAccessAuthWarn", "-LinkedNotesUIService",
        "-com.apple.weather.menu", "-com.apple.appkit.xpc.openAndSavePanelService",
        "-WallpaperAerialsExtension", "-WallpaperLegacyExtension", "-WallpaperMacintoshExtension",
        "-WallpaperSequoiaExtension", "-NeptuneOneWallpaper", "-Maccy", "-Bob", "-Mole", "-Mos", "-iBar",
        "-bowel", "-PixPin", "-Squirrel", "-Input Source Pro", "-magpie", "-cua-driver",
    ]
    assert len(group_b) == 31

    def check(stage, rules, error=None):
        header = [f"# policy-stage: {stage}"] if stage else []
        path.write_text("\n".join(header + rules) + "\n", encoding="utf-8")
        errors, summary = ci.check_nvmtl_allow(path)
        if error:
            _expect_fail(errors, error, f"{stage}: {rules}")
        else:
            assert not errors, errors
            assert summary == f"{len(rules)} rules"

    phase3a = ["-VTDecoderXPCService", "-VTEncoderXPCService", "-SecurityAgent"]
    phase3a_retired = ["-iconservicesagent", "-iconservicesd", "-Dock", "-alma-ocr", "-photoanalysisd"]
    required_by_stage = {
        "legacy": core, "phase1": core, "phase2": core, "phase3a": phase3a, "phase3": [],
    }
    for stage, denies in [("legacy", browser + group_b + last), ("phase1", group_b + last),
                          ("phase2", last), ("phase3a", phase3a), ("phase3", [])]:
        rules = denies + armed + ["*"]
        check(stage, rules)
        check(stage, rules[:-1], "Missing catch-all")
        check(stage, rules + ["*"], "Duplicate catch-all")
        for rule in armed + required_by_stage[stage]:
            check(stage, [r for r in rules if r != rule], rule)
        for bad, error in [("!*", "Wildcard"), ("-Foo?", "Wildcard"), ("-WindowServer", "Conflicting"),
                           ("-Test ", "trailing whitespace"), ("-Test#x", "inline"),
                           ("#" + "界" * 84, "250 B")]:
            check(stage, [bad] + rules, error)

    tail = armed + ["*"]
    for rule in browser:
        check(None, [r for r in browser if r != rule] + last + tail, rule)
        check("phase1", [rule] + last + tail, "retired browser")
    for rule in browser + group_b:
        check("phase2", [rule] + last + tail, "unexpected deny")
    for rule in phase3a_retired + ["Dock", "!Dock", "+Dock"]:
        check("phase3a", [rule] + phase3a + tail, "unexpected rule")
    for rule in ["-Dock", "Dock", "!Dock", "+Dock", " -Dock"]:
        check("phase3", [rule] + tail, "unexpected rule")
    check("phase3", ["!Terminal"] + tail, "duplicate rule")
    check("phase3", ["#x\x00-Dock"] + tail, "non-printable")
    legacy = browser + last + tail
    check("future", legacy, "unknown policy-stage")
    check("legacy", ["# policy-stage: phase3"] + tail, "duplicate")
    check("phase3", ["# policy-stage: phase3"] + tail, "duplicate")
    check(None, [armed[0], "# policy-stage: phase3"] + tail[1:], "misplaced")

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

        # Valid config with kext-dir & acpi-dir passes (XML format explicitly exercised)
        p_ok = _write_plist(tmp / "ok.plist", base_cfg, fmt=plistlib.FMT_XML)
        errs, _ = ci.check_plist(p_ok, acpi_dir=acpi_dir, kext_dir=kdir)
        assert not errs, f"Valid config rejected: {errs}"

        def config(*, add="", remove=(), **enabled):
            c = copy.deepcopy(base_cfg)
            for k in c["Kernel"]["Add"]:
                name = k["BundlePath"].removesuffix(".kext")
                if name in enabled:
                    k["Enabled"] = enabled[name]
            nv = c["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]
            args = [a for a in nv["boot-args"].split() if a not in remove]
            if add and add not in args:
                args.append(add)
            nv["boot-args"] = " ".join(args)
            return c

        full = dict(acpi_dir=acpi_dir, kext_dir=kdir)
        def check(cfg, error=None, **opts):
            errors = ci.check_plist(_write_plist(tmp / "case.plist", cfg), **opts)[0]
            if error:
                _expect_fail(errors, error, str(opts))
            else:
                assert not errors, errors

        ui = ci.NVRAM_APPLE_UI_GUID
        for path, value, msg in [
            (("NVRAM", "WriteFlash"), True, "WriteFlash"),
            (("NVRAM", "Add", ui, "UIScale"), b"\x01", "UIScale"),
            (("Kernel", "Add", 0, "Comment"), "Lilu \u2014 bad dash", "Non-ASCII"),
            (("Kernel", "Quirks", "DisableLinkeditJettison"), False, "DisableLinkeditJettison"),
        ]:
            node = c = config()
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            check(c, msg)
        c = config()
        c["NVRAM"]["Delete"][ui].remove("UIScale")
        check(c, "UIScale")
        for bp in ("CpuTopologyRebuild.kext", "ForbiddenItlwm.kext",
                   "VoodooI2C.kext/Contents/PlugIns/VoodooInput.kext"):
            c = config()
            c["Kernel"]["Add"].append(dict(BundlePath=bp, Enabled=True, ExecutablePath="", PlistPath="Contents/Info.plist"))
            check(c, "exactly 1 enabled VoodooInput" if "/" in bp else bp, max_kexts=30)
        for first, second, message in [
            ("BlueToolFixup", "BTLEAdvFixup", "after BlueToolFixup"),
            ("VoodooI2C", "VoodooI2CHID", "load order"),
            ("Lilu", "SimpleHDA", "load after Lilu.kext"),
        ]:
            c = config()
            entries = c["Kernel"]["Add"]
            names = [k["BundlePath"] for k in entries]
            i, j = (names.index(n + ".kext") for n in (first, second))
            entries[i], entries[j] = entries[j], entries[i]
            check(c, message)
        check(config(add="-ctrfixcnt"), "-ctrfixcnt")
        check(config(IntelBTPatcher=True), "mutually exclusive", max_kexts=30)
        check(config(SimpleHDA=True, VoodooHDA_BL=True), "mutually exclusive", max_kexts=30)
        c_rb = config(IntelBTPatcher=True, BTLEAdvFixup=False)
        check(c_rb, "-btleadv")
        c_rb["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"] = " ".join(
            t for t in c_rb["NVRAM"]["Add"][ci.NVRAM_BOOT_GUID]["boot-args"].split() if not t.startswith("-btleadv")
        )
        p_rb = _write_plist(tmp / "bt-rb.plist", c_rb)
        for name, old, minimum in [("IntelBTPatcher", "2.4.0", "2.5.3"), ("BTLEAdvFixup", "0.9.12", "0.9.13"),
                                   ("VoodooI2C", "2.9.1", "2.9.2")]:
            tree = shutil.copytree(kdir, tmp / name)
            contents = tree / f"{name}.kext/Contents"
            rollback = name == "IntelBTPatcher"
            if rollback:
                (contents / "MacOS").mkdir(parents=True, exist_ok=True)
                (contents / "MacOS" / name).write_bytes(b"\0")
            (contents / "Info.plist").write_bytes(plistlib.dumps(dict(CFBundleShortVersionString=old)))
            _expect_fail(ci.check_plist(p_rb if rollback else p_ok, kext_dir=tree)[0], "< " + minimum, name)

        poll = "-vi2c-force-polling"
        c = config(remove=[poll])
        check(c, poll)
        check(c, poll, acpi_dir=acpi_dir, kext_dir=None)
        check(c, acpi_dir=acpi_dir, kext_dir=None, allow_missing_kext_dir=True)
        check(config(add=poll))
        gpio = "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext/Contents"
        for fault in ("noexe", "noINTC1083"):
            tree = shutil.copytree(kdir, tmp / fault)
            if fault == "noexe":
                (tree / gpio / "MacOS/VoodooGPIO").unlink()
            else:
                (tree / gpio / "Info.plist").write_bytes(plistlib.dumps(dict(CFBundleShortVersionString="1.1")))
            check(c, poll, acpi_dir=acpi_dir, kext_dir=tree)
        bad_pin_acpi = tmp / "ACPIBadPin"
        shutil.copytree(acpi_dir, bad_pin_acpi)
        tpdx_raw = bytearray((bad_pin_acpi / "SSDT-TPDX.aml").read_bytes())
        pin_pos = tpdx_raw.find(b"\x49\x00\\_SB.GPI0")
        assert pin_pos != -1
        tpdx_raw[pin_pos] = 0x48
        tpdx_raw[9] = (tpdx_raw[9] + 1) & 0xFF  # keep ACPI table checksum valid
        (bad_pin_acpi / "SSDT-TPDX.aml").write_bytes(bytes(tpdx_raw))
        check(c, poll, acpi_dir=bad_pin_acpi, kext_dir=kdir)
        c = copy.deepcopy(base_cfg)
        for a in c["ACPI"]["Add"]:
            if a["Path"] == "SSDT-FTSC-OFF.aml":
                a["Enabled"] = False
        _expect_fail(ci.check_plist(_write_plist(tmp / "v2c-ssdt.plist", c))[0], "SSDT-FTSC-OFF.aml", "missing SSDT-FTSC-OFF")

        pm = "xegfx.s0ix_pm=1"
        check(config(remove=[pm], UEFIGraphicsFB=False), "UEFIGraphicsFB.kext", **full)
        check(config(add=pm, UEFIGraphicsFB=False), **full)
        check(config(add=pm, UEFIGraphicsFB=True), "fWsWait=1", **full)
        c_d3 = config(add="-s0ixd3")
        stock_kdir = tmp / "Kexts-stock-s0ix"
        _build_full_kext_tree(c_d3, stock_kdir)
        (stock_kdir / "S0ixStandby.kext/Contents/MacOS/S0ixStandby").write_bytes(b"\x00stock\x00")
        check(c_d3, "stock S0ixStandby", acpi_dir=acpi_dir, kext_dir=stock_kdir)
        check(config(add="-s0ixd3", S0ixStandby=False), "need an enabled S0ixStandby.kext")
        check(config(remove=["xegfx.nvram_trace=0"]), "xegfx.nvram_trace=0")
        _expect_fail(ci.check_plist(p_ok, max_kexts=10)[0], "budget exceeded", "max_kexts")

        # MADT bad checksum & non-ascending APIC IDs rejected
        bad_acpi = tmp / "ACPI"
        shutil.copytree(acpi_dir, bad_acpi)
        madt = bytearray((bad_acpi / "APIC-FLMH-BSP0.aml").read_bytes())
        madt[47] = 16  # flip slot 0 BSP from 32 -> 16
        (bad_acpi / "APIC-FLMH-BSP0.aml").write_bytes(bytes(madt))
        errs, _ = ci.check_plist(p_ok, acpi_dir=bad_acpi)
        _expect_fail(errs, "checksum mismatch", "MADT bad checksum")
        _expect_fail(errs, "BSP apic_id=16 != 32", "MADT bad BSP")

        # nvmtl-allow.txt unsafe wildcards, rules-after-wildcard, missing required entry, and live drift rejected
        _check_policy_stages(tmp / "policy.txt")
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

        no_sec = tmp / "nosec-allow.txt"
        no_sec.write_text(good_allow.read_text().replace("-SecurityAgent\n", ""), encoding="utf-8")
        _expect_fail(ci.check_nvmtl_allow(no_sec)[0], "-SecurityAgent", "missing -SecurityAgent")
        _expect_fail(ci.check_nvmtl_allow(good_allow, live_path=no_sec)[0], "differs", "live allow drift")

        # AuxKC exact 4 WTL kexts passes; missing XeGfxDisplay or XeGfx in /Library/Extensions or AuxKC rejected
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

        def repo_fixture(name):
            root = tmp / name
            shutil.copytree(acpi_dir, root / "efi/reference/OC/ACPI")
            for rel in ("efi/reference/OC/config.plist", "subsystems/security/nvmtl-allow.txt",
                        "subsystems/wireless/patches/tahoe-ax201.patch"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(REPO / rel, root / rel)
            return root

        fake_repo = repo_fixture("fake")
        (fake_repo / "platform/tools").mkdir(parents=True)
        (fake_repo / "platform/tools/bad.sh").write_text(
            "#!/bin/bash\n# comment about disk0s1 and spindump is fine\ndiskutil mount disk0s1\nspindump 1\necho /Us" + "ers/alice\n", encoding="utf-8")
        (fake_repo / "subsystems/wireless/patches/tahoe-ax201.patch").write_text(
            "+int getTxQueueSize() { return 256; }\n+idx = ring->cur % ring_count;\n", encoding="utf-8")
        (fake_repo / "BTLEAdvFixup-0.9.9-Tahoe.zip").write_bytes(b"x")
        r_errs, _ = ci.check_repo(fake_repo)
        for error in ("disk0s1", "spindump", "hardcoded user path", "ring->cur % ring_count",
                      "getTxQueueSize()=256", "BTLEAdvFixup-0.9.9-Tahoe.zip"):
            _expect_fail(r_errs, error, "repo")
        fake_vendor = tmp / "vendor"
        (fake_vendor / "legacy").mkdir(parents=True)
        (fake_vendor / "legacy/ForbiddenItlwm-0.7.0-beta.1-Tahoe.zip").write_bytes(b"x")
        _expect_fail(ci.check_vendor(fake_vendor)[0], "ForbiddenItlwm", "vendor legacy archive")
        for arg in ci.REQUIRED_BOOT_ARGS_PRESENT:
            check(config(remove=[arg]), arg)
        check(config(remove=["-xedisp=1"]), "-xedisp=1", **full)
        for dead_tok in ("xegfxagdc_fbcapex=1", "xegfxaccel_gpufb=1", "xegfx_gt_min=1200", "vi2c-idle-ms=100"):
            check(config(add=dead_tok), dead_tok, **full)
        scaler_patch = tmp / "diy-scaler.patch"
        scaler_patch.write_text(
            "+// comment mentioning PS_CTRL is fine\n+writel(PS_WIN_SZ, size);\n", encoding="utf-8")
        sc_errs: list[str] = []
        ci._check_patch_hacks(scaler_patch, sc_errs)
        _expect_fail(sc_errs, "PS_WIN_SZ", "DIY scaler register in patch")
        assert not any("PS_CTRL" in e for e in sc_errs), f"comment false positive: {sc_errs}"

        nvmtl_patch = tmp / "nvmtl-bad.patch"
        nvmtl_patch.write_text("+ctx->_optShadow = true;\n", encoding="utf-8")
        nv_errs: list[str] = []
        ci._check_patch_hacks(nvmtl_patch, nv_errs)
        _expect_fail(nv_errs, "_optShadow", "excluded NVMTL experiment in patch")
        nmi_repo = repo_fixture("nmi")
        (nmi_repo / "bad_nmi.sh").write_text("#!/bin/sh\nstackshot -f /tmp/x\nfs_usage -w\n", encoding="utf-8")
        nmi_errs, _ = ci.check_repo(nmi_repo)
        _expect_fail(nmi_errs, "stackshot forbidden", "stackshot in shell script")
        _expect_fail(nmi_errs, "fs_usage forbidden", "fs_usage in shell script")

        for name in ("rule.mdc", "hook.json", "note.txt"):
            (nmi_repo / name).write_text("local /Us" + "ers/alice/file")
        path_errors, _ = ci.check_repo(nmi_repo)
        for name in ("rule.mdc", "hook.json", "note.txt"):
            _expect_fail(path_errors, name + ":1: hardcoded user path", name)

        # Public-repo privacy gate: non-zero SMBIOS, tokens, private keys, Notion links, real MACs rejected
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
        leak_repo = repo_fixture("leak")
        shutil.copy(REPO / "AGENTS.md", leak_repo / "AGENTS.md")
        shutil.copy(REPO / "subsystems/wireless/patches/tahoe-ax201.patch", leak_repo / "subsystems/wireless/patches/tahoe-ax201.patch")
        (leak_repo / "notes.md").write_text(
            "tok=" + "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2\n"
            + "-----BEG" + "IN OPENSSH PRIVATE KEY-----\n"
            + "https://app.not" + "ion.com/p/deadbeef\n"
            + "mac=" + "aa:bb:cc" + ":dd:ee:01\n", encoding="utf-8")
        (leak_repo / "flmh").write_bytes(b"# extensionless CLI\r\n")
        lk_errs, _ = ci.check_repo(leak_repo)
        for error in ("CR byte in flmh", "GitHub token", "private key header", "private Notion link", "hardware MAC"):
            _expect_fail(lk_errs, error, "privacy")

        c = config()
        entries = c["Kernel"]["Add"]
        nm = next(k for k in entries if k["BundlePath"] == "NMTrust.kext")
        entries.append(entries.pop(entries.index(nm)))
        check(c, "immediately after Lilu.kext")
        c = config()
        next(k for k in c["Kernel"]["Add"] if k["BundlePath"] == "NMTrust.kext")["MinKernel"] = "24.0.0"
        check(c, "MinKernel='25.0.0'")
        check(config(AMFIPass=False, NMTrust=False), "AMFI trust kext")
        amfi = ("amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0")
        check(config(AMFIPass=False, remove=amfi), **full)
        check(config(AMFIPass=False, remove=amfi, add="amfi=0x80"), "must not retain AMFI-disable boot-arg")
        c = config(AMFIPass=True, NMTrust=True)
        _build_full_kext_tree(c, kdir)
        check(c, **full)
        check(config(AMFIPass=True, NMTrust=False), **full)

        # Architecture manifest v2 invariants: real repo passes; missing patch, missing builder script, unknown upstream rejected
        man_errs, man_sum = ci.check_manifest(REPO)
        assert not man_errs, f"Real repo failed check_manifest: {man_errs}"
        assert "v2:" in man_sum and "builders" in man_sum, f"Unexpected manifest summary: {man_sum}"

        m_repo = tmp / "manifest_repo"
        patch = "subsystems/display-kms/patches/kernel/xegfx-kms-shmem-multipage-and-lowmem.patch"
        builder = "subsystems/graphics-metal/build_libdrm_flmh.py"
        for rel in (builder, patch):
            (m_repo / rel).parent.mkdir(parents=True)
            shutil.copy(REPO / rel, m_repo / rel)
        (m_repo / "platform").mkdir()
        base = json.loads((REPO / "platform/manifest.json").read_text())
        drm = dict(repo="mesa/drm", url="https://gitlab.freedesktop.org/mesa/libdrm.git", rev=base["upstreams"]["libdrm"]["rev"])
        for error in (None, "missing patch", "missing component script", "unknown upstream"):
            patches = [patch]
            builders = {"libdrm": dict(layer="L2", script=builder, upstreams=["libdrm"])}
            if error == "missing patch":
                patches.append("subsystems/display-kms/patches/does-not-exist.patch")
            elif error == "missing component script":
                builders["broken"] = dict(layer="L2", script="subsystems/does-not-exist.py")
            elif error:
                builders["libdrm"]["upstreams"] = ["does_not_exist"]
            data = dict(schema_version=2, platform=base["platform"], layers=base["layers"], upstreams=dict(libdrm=drm),
                        patches=dict(kms_core=patches), components=dict(active_builders=builders))
            (m_repo / "platform/manifest.json").write_text(json.dumps(data) + "\n")
            errors = ci.check_manifest(m_repo)[0]
            if error:
                _expect_fail(errors, error, "manifest")
            else:
                assert not errors, errors

    print("PASS: check_invariants.py positive + negative regression tests (20 groups)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
