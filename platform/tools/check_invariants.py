#!/usr/bin/env python3
"""Offline repository gates and live OpenCore, AuxKC and NMTrust checks."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import plistlib
import re
import struct
import subprocess
import sys

NVRAM_BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
NVRAM_APPLE_UI_GUID = "4D1EDE05-38C7-4A6A-9CC6-4BCCA8B38C14"

REQUIRED_CORE_KEXTS = (
    "Lilu.kext", "VirtualSMC.kext", "SMCBatteryManager.kext",
    "CpuTscSync.kext", "RestrictEvents.kext", "NVMeFix.kext",
    "MCEReporterDisabler.kext", "UEFIGraphicsFB.kext", "VoodooPS2Controller.kext",
    "VoodooPS2Controller.kext/Contents/PlugIns/VoodooInput.kext", "VoodooPS2Controller.kext/Contents/PlugIns/VoodooPS2Keyboard.kext", "AirportItlwm-Tahoe.kext",
    "XeGfx.kext",
)

AMFI_DISABLE_BOOT_ARG_KEYS = frozenset({
    "amfi", "amfi_get_out_of_my_way", "amfi_allow_any_signature",
    "cs_enforcement_disable", "amfi_disable_library_validation",
})

NMTRUST_SCAN_SUBDIRS = ("XeMTLDriver.bundle", "xemtl", "NVMTLDriver.bundle", "nvmtl")
NMTRUST_SKIP_DIRS = frozenset({"aircache", "spvcache", "mesa-ro"})

BANNED_KEXTS = {
    "CpuTopologyRebuild.kext": "Hangs on Meteor Lake BSP=APIC 32 topology",
    "ForbiddenItlwm.kext": "Superseded by AirportItlwm-Tahoe (stock ForbiddenItlwm lacks MTL MA-B0 API 83 MLD)",
    "AppleALC.kext": "Embedded inside SimpleHDA.kext 1.0.3+; do not duplicate",
    "IntelSpeedShiftEPP.kext": "Causes mp_rv_action 15/16 panics under XeGfx GuC IRQs (47ab975)",
}
BANNED_BOOT_ARG_PREFIXES = ("issepp_",)
DEAD_BOOT_ARG_KEYS = {
    "xegfxagdc_fbcapex": "Dead pre-KMS XeGfxAGDC boot-arg (unused under KMS -xedisp=1)",
    "xegfxaccel_gpufb": "Dead pre-KMS XeGfxAccel boot-arg (unused under KMS -xedisp=1)",
    "xegfx_gt_min": "Dead pre-KMS XeGfx SLPC boot-arg (unused under KMS XeGfx 0.0.44)",
    "vi2c-idle-ms": "Dead VoodooI2C polling boot-arg (native GPIO IRQ active via INTC1083 + SSDT-TPDX)",
}
LPE_BANNED_APIC_IDS = frozenset({64, 66})
BANNED_BOOT_ARGS = {"-ctrfixcnt": "Blocked on Meteor Lake BSP=APIC 32 topology"}
V2C_ORDERED = (
    "VoodooI2C.kext/Contents/PlugIns/VoodooI2CServices.kext",
    "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext",
    "VoodooI2C.kext",
    "VoodooI2CHID.kext",
)

LEGACY_BLOCKLIST_ARCHIVES = {
    "IntelBluetoothFirmware.zip", "BTLEAdvFixup-0.9.9-Tahoe.zip",
    "ForbiddenItlwm-0.7.0-beta.1-Tahoe.zip", "AppleALC-RELEASE.zip",
    "SimpleHDA-RELEASE.zip", "VoodooHDA.kext-368.zip",
    "XeGfxIntelFB-0.10.zip",
}
DIY_SCALER_RES = tuple(re.compile(rf"\bPS_{reg}\b") for reg in ("CTRL", "WIN_SZ", "WIN_POS", "PWR_GATE"))
NVMTL_FORBIDDEN_RES = (re.compile("_optShadow"), re.compile("opt_resolve"),
                       re.compile(r"Image\s*Arena", re.I), re.compile("image_arena"))
REQUIRED_BOOT_ARGS_PRESENT = ("xegfx.nvram_trace=0", "xegfx.irqoff_check=0", "itlwm_mtl_internal_aux=1",
                              "itlwm_he=1", "-xedisp=1")
NVMTL_BROWSER_DENY = ("-com.apple.WebKit.GPU", "-com.apple.WebKit.WebContent", "-Safari")
NVMTL_CORE_DENY = ("-VTDecoderXPCService", "-VTEncoderXPCService", "-iconservicesagent", "-iconservicesd", "-Dock")
NVMTL_REQ_DENY = NVMTL_BROWSER_DENY + NVMTL_CORE_DENY
# Bound phase2 by the final eight so renamed or new denies cannot replace retired B entries.
NVMTL_PHASE2_DENY = NVMTL_CORE_DENY + ("-SecurityAgent", "-alma-ocr", "-photoanalysisd")
# Bound phase3a by the final three (VT* + SecurityAgent) after retiring Vision/VFX/Dock five.
NVMTL_PHASE3A_DENY = ("-VTDecoderXPCService", "-VTEncoderXPCService", "-SecurityAgent")
NVMTL_STAGE_REQUIRED = {"legacy": NVMTL_REQ_DENY, "phase1": NVMTL_CORE_DENY,
                        "phase2": NVMTL_CORE_DENY, "phase3a": NVMTL_PHASE3A_DENY, "phase3": ()}
NVMTL_REQ_ALLOW = ("!WindowServer", "!loginwindow", "!Terminal", "!WallpaperAgent",
                   "!WallpaperImageExtension", "!WallpaperVideoExtension")
AUXKC_EXPECTED_WTL = {f"org.watchthelight.XeGfx{name}" for name in ("Accel", "AGDC", "Display", "IntelFB")}

HOME_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/" + "User" + r"s/[A-Za-z0-9._-]+")
DANGER_DISK0S1_RE = re.compile(r"\bdisk0s1\b")
DANGER_NMI_SAMPLE_RE = re.compile(r"\b(?:spindump|stackshot|fs_usage)\b")
DANGER_SPINDUMP_RE = DANGER_NMI_SAMPLE_RE

PUBLIC_ZERO_SMBIOS = {
    "MLB": "00000000000000000",
    "SystemSerialNumber": "000000000000",
    "SystemUUID": "00000000-0000-0000-0000-000000000000",
    "ROM": b"\x00" * 6,
}
SECRET_TOKEN_RES = (
    ("GitHub token", re.compile(r"\b(?:" + "gh" + r"[po]_[A-Za-z0-9]{20,}|" + "github_" + r"pat_[A-Za-z0-9_]{20,})")),
    ("AWS access key", re.compile(r"\b" + "AK" + r"IA[0-9A-Z]{16}\b")),
    ("private key header", re.compile(r"-----BEG" + r"IN [A-Z ]*PRIVATE KEY-----")),
    ("private Notion link", re.compile(r"https?://(?:www\.|app\.)?not" + r"ion\.(?:so|com)/", re.I)),
)
REAL_MAC_RE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
BENIGN_MACS = frozenset({"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"})
LF_EXTS = {".mdc", ".sh", ".py", ".md", ".dsl", ".patch", ".yml", ".yaml"}
PATH_EXTS = {".mdc", ".json", ".plist", ".patch", ".txt", ".sh", ".py", ".md", ".yml", ".yaml"}
DANGER_EXTS = {".sh", ".py", ".yml", ".yaml"}
PRIVACY_EXTS = {".mdc", ".sh", ".py", ".md", ".dsl", ".patch", ".yml", ".yaml", ".json", ".txt", ".plist"}
_TEXT_SCAN_EXTS = LF_EXTS | PATH_EXTS | DANGER_EXTS | PRIVACY_EXTS
VER_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?")
C_COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_HOME_PATH_LITERAL = "/" + "User" + "s/"
_BUILDER_FORBIDDEN_FAST_RE = re.compile(
    r"\bPS_(?:CTRL|WIN_SZ|WIN_POS|PWR_GATE)\b|_optShadow|opt_resolve|(?i:Image\s*Arena)|image_arena"
)

def _might_have_privacy_issue(text):
    return any(s in text for s in ("ghp_", "gho_", "github_pat_", "AKIA", "PRIVATE KEY-----")) or (
        "notion." in text.lower() or (":" in text and REAL_MAC_RE.search(text) is not None))

def _might_have_builder_forbidden(text):
    return _BUILDER_FORBIDDEN_FAST_RE.search(text) is not None

def _check_builder_line(code, location, errors):
    for label, patterns in (("DIY plane-scaler register", DIY_SCALER_RES),
                            ("excluded NVMTL experiment", NVMTL_FORBIDDEN_RES)):
        for rx in patterns:
            if rx.search(code):
                errors.append(f"{location}: {label} '{rx.pattern}' forbidden")

def _parse_ver(plist_path: pathlib.Path) -> tuple[str, tuple[int, int, int]]:
    try:
        ver_str = str(plistlib.loads(plist_path.read_bytes()).get("CFBundleShortVersionString", "0.0.0")).strip()
    except Exception:
        return "<corrupt>", (0, 0, 0)
    m = VER_RE.match(ver_str)
    if not m:
        return ver_str, (0, 0, 0)
    return ver_str, tuple(int(x) if x is not None else 0 for x in m.groups())

def _check_ascii_comments(obj: object, errors: list[str], path: str = "") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}/{k}" if path else str(k)
            if k == "Comment" and isinstance(v, str):
                bad = [ch for ch in v if not (0x20 <= ord(ch) <= 0x7E)]
                if bad:
                    errors.append(f"Non-ASCII character(s) {bad!r} in {p}: {v!r}")
            else:
                _check_ascii_comments(v, errors, p)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _check_ascii_comments(item, errors, f"{path}[{idx}]")

def _check_acpi_table(apath: pathlib.Path, name: str, errors: list[str]) -> None:
    if not apath.is_file():
        errors.append(f"Enabled ACPI table missing on disk: {apath}")
        return
    raw = apath.read_bytes()
    if len(raw) < 36:
        errors.append(f"Enabled ACPI table too small ({len(raw)} B): {name}")
        return
    tlen = int.from_bytes(raw[4:8], "little")
    if tlen != len(raw):
        errors.append(f"ACPI length mismatch in {name}: header={tlen} != file={len(raw)}")
    if (sum(raw) & 0xFF) != 0:
        errors.append(f"ACPI checksum mismatch in {name}: sum&0xFF={sum(raw) & 0xFF}")
    if raw[:4] != b"APIC":
        return
    if len(raw) < 44:
        errors.append(f"MADT {name} too small for APIC header ({len(raw)} B < 44 B)")
        return

    off, seen_disabled, enabled_apics, slot = 44, False, [], 0
    while off < len(raw):
        if off + 2 > len(raw):
            errors.append(f"Malformed MADT trailing byte at offset {off} in {name}")
            break
        etype, elen = raw[off], raw[off + 1]
        if elen < 2 or off + elen > len(raw):
            errors.append(f"Malformed MADT record at offset {off} in {name}")
            break
        if etype == 0:
            if elen != 8:
                errors.append(f"Malformed MADT Type 0 record length {elen} != 8 at offset {off} in {name}")
                break
            proc_id, apic_id = raw[off + 2], raw[off + 3]
            if int.from_bytes(raw[off + 4 : off + 8], "little") & 1:
                if seen_disabled:
                    errors.append(f"MADT {name} has enabled CPU (slot={slot}, apic_id={apic_id}) after disabled slot")
                if proc_id != slot:
                    errors.append(f"MADT {name} slot={slot} has non-contiguous proc_id={proc_id}")
                if apic_id in LPE_BANNED_APIC_IDS:
                    errors.append(f"MADT {name} enables banned cacheless LP-E APIC ID {apic_id}")
                enabled_apics.append(apic_id)
            else:
                seen_disabled = True
            slot += 1
        off += elen
    if not enabled_apics:
        errors.append(f"MADT {name} has zero enabled Type 0 CPUs")
        return
    if enabled_apics[0] != 32:
        errors.append(f"MADT {name} slot 0 BSP apic_id={enabled_apics[0]} != 32 (FLMH BSP0)")
    aps = enabled_apics[1:]
    if 32 in aps:
        errors.append(f"MADT {name} duplicates BSP apic_id=32 in AP list ({aps})")
    if not all(x < y for x, y in zip(aps, aps[1:])):
        errors.append(f"MADT {name} non-BSP APIC IDs not strictly ascending ({aps})")

def _has_valid_mtl_gpioint_aml(raw: bytes) -> bool:
    """Verify ACPI 6.x Large Resource GpioInt (0x8c) targets \\_SB.GPI0 pin 0x0049 Level/ActiveLow."""
    idx = raw.find(b"\x8c")
    while idx != -1:
        if idx + 23 <= len(raw):
            ln, rev, ctype, gflags, iflags, _pull, _drv, _deb, pin_off, _ridx, src_off, ven_off, _ven_len = (
                struct.unpack_from("<HBBHHBHHHBHHH", raw, idx + 1)
            )
            desc_end = idx + 3 + ln
            if (
                rev == 1
                and ctype == 0
                and desc_end <= len(raw)
                and 23 <= pin_off < src_off <= ven_off <= 3 + ln
                and (src_off - pin_off) % 2 == 0
                and (gflags & 0x1) == 1
                and (iflags & 0x1) == 0
                and ((iflags >> 1) & 0x3) == 1
            ):
                pin_cnt = (src_off - pin_off) // 2
                pins = struct.unpack_from(f"<{pin_cnt}H", raw, idx + pin_off)
                src = raw[idx + src_off : idx + ven_off].split(b"\x00", 1)[0]
                if 0x0049 in pins and src == b"\\_SB.GPI0":
                    return True
        idx = raw.find(b"\x8c", idx + 1)
    return False

def _gpio_ready(entries, acpi_dir, kext_dir, allow_missing):
    bundle = V2C_ORDERED[1]
    exe = next((e.get("ExecutablePath") for e in entries if e.get("BundlePath") == bundle), None)
    aml = acpi_dir and acpi_dir / "SSDT-TPDX.aml"
    if not exe or not aml or not aml.is_file() or not _has_valid_mtl_gpioint_aml(aml.read_bytes()):
        return False
    if kext_dir is None:
        return allow_missing
    root = kext_dir / bundle
    info, binary = root / "Contents/Info.plist", root / exe
    if not info.is_file() or not binary.is_file() or not binary.stat().st_size:
        return False
    personalities = plistlib.loads(info.read_bytes()).get("IOKitPersonalities", {})
    return any("INTC1083" in (p.get("IONameMatch") or []) for p in personalities.values() if isinstance(p, dict))

def check_plist(cfg_path, acpi_dir=None, kext_dir=None, max_kexts=28, allow_missing_kext_dir=False):
    errors: list[str] = []
    if not cfg_path.is_file():
        return [f"Missing config.plist: {cfg_path}"], ""
    try:
        cfg = plistlib.loads(cfg_path.read_bytes())
    except Exception as exc:
        return [f"Invalid plist {cfg_path}: {exc}"], ""

    _check_ascii_comments(cfg, errors)
    nvram = cfg.get("NVRAM", {})
    added = nvram.get("Add", {})
    if nvram.get("WriteFlash") is not False:
        errors.append("NVRAM->WriteFlash must be False")
    if added.get(NVRAM_APPLE_UI_GUID, {}).get("UIScale") != b"\x02":
        errors.append(f"NVRAM->Add->{NVRAM_APPLE_UI_GUID}->UIScale must be <02>")
    if "UIScale" not in nvram.get("Delete", {}).get(NVRAM_APPLE_UI_GUID, []):
        errors.append(f"NVRAM->Delete->{NVRAM_APPLE_UI_GUID} must include 'UIScale'")
    if cfg.get("UEFI", {}).get("Output", {}).get("UIScale") != -1:
        errors.append("UEFI->Output->UIScale must be -1 when NVRAM UIScale is set")
    toks = str(added.get(NVRAM_BOOT_GUID, {}).get("boot-args", "")).split()
    kv_effective = dict(t.split("=", 1) for t in toks if "=" in t)
    s0ix_pm_active = kv_effective.get("xegfx.s0ix_pm") == "1"
    enabled_entries = [e for e in cfg.get("Kernel", {}).get("Add", []) if e.get("Enabled") is True]
    enabled_list = [str(e.get("BundlePath", "")) for e in enabled_entries]
    enabled_set = set(enabled_list)
    for req in REQUIRED_CORE_KEXTS:
        if req == "UEFIGraphicsFB.kext" and s0ix_pm_active:
            continue
        if req not in enabled_set:
            errors.append(f"Required core kext missing or disabled in Kernel->Add: {req}")
    if s0ix_pm_active and "UEFIGraphicsFB.kext" in enabled_set:
        errors.append("UEFIGraphicsFB.kext must be disabled when xegfx.s0ix_pm=1 is active (fWsWait=1)")
    if "AMFIPass.kext" not in enabled_set and "NMTrust.kext" not in enabled_set:
        errors.append("Required AMFI trust kext missing or disabled: enable AMFIPass.kext or NMTrust.kext")

    # The stock and patched builds share a version, so check the executable marker.
    s0ix_flmh_args = [a for a in ("-s0ixd3", "-s0ixl12noclkpm") if a in toks]
    if s0ix_flmh_args:
        s0ix_entry = next((e for e in enabled_entries if e.get("BundlePath") == "S0ixStandby.kext"), None)
        if s0ix_entry is None:
            errors.append(f"boot-args {' '.join(s0ix_flmh_args)} need an enabled S0ixStandby.kext (FLMH-patched)")
        elif kext_dir is not None:
            exe = kext_dir / "S0ixStandby.kext" / str(s0ix_entry.get("ExecutablePath") or "Contents/MacOS/S0ixStandby")
            if exe.is_file() and b"s0ixl12noclkpm" not in exe.read_bytes():
                errors.append(f"stock S0ixStandby ({exe}): install the FLMH-patched build for {s0ix_flmh_args}")
    if len(enabled_entries) > max_kexts:
        errors.append(f"Kext budget exceeded: {len(enabled_entries)} > MAX_ENABLED_KEXTS={max_kexts}")
    for e in enabled_entries:
        bp = str(e.get("BundlePath", ""))
        ep = str(e.get("ExecutablePath", ""))
        pp = str(e.get("PlistPath", "Contents/Info.plist"))
        if kext_dir is not None:
            bpath = kext_dir / bp
            if not bpath.exists():
                errors.append(f"Enabled kext BundlePath missing on disk: {bpath}")
            else:
                if pp and not (bpath / pp).is_file():
                    errors.append(f"Enabled kext PlistPath missing on disk: {bpath / pp}")
                if ep and not (bpath / ep).is_file():
                    errors.append(f"Enabled kext ExecutablePath missing on disk: {bpath / ep}")
        if bp in BANNED_KEXTS:
            errors.append(f"Banned kext enabled ({bp}): {BANNED_KEXTS[bp]}")
    for req in REQUIRED_BOOT_ARGS_PRESENT:
        rk, rv = req.split("=", 1)
        if kv_effective.get(rk) != rv:
            errors.append(f"Missing or overridden required boot-arg '{req}'")
    for arg, reason in BANNED_BOOT_ARGS.items():
        if arg in toks:
            errors.append(f"Banned boot-arg '{arg}' present: {reason}")
    for tok in toks:
        tkey = tok.split("=", 1)[0]
        if tok.startswith(BANNED_BOOT_ARG_PREFIXES):
            errors.append(f"Banned boot-arg '{tok}' present (companion of banned kext)")
        elif tkey in DEAD_BOOT_ARG_KEYS:
            errors.append(f"Dead boot-arg '{tok}' present: {DEAD_BOOT_ARG_KEYS[tkey]}")
    acpi_enabled = {str(a.get("Path", "")) for a in cfg.get("ACPI", {}).get("Add", []) if a.get("Enabled") is True}
    if "APIC-FLMH-BSP0.aml" not in acpi_enabled:
        errors.append("Required MADT table 'APIC-FLMH-BSP0.aml' missing or disabled in ACPI->Add")
    if "IntelBTPatcher.kext" in enabled_set:
        if "BTLEAdvFixup.kext" in enabled_set:
            errors.append("IntelBTPatcher.kext and BTLEAdvFixup.kext are mutually exclusive (Tahoe double-hook panic)")
        if "-btleadv" in toks:
            errors.append("boot-arg '-btleadv' must not be set while IntelBTPatcher.kext is enabled")
    if "BTLEAdvFixup.kext" in enabled_set:
        if "-btleadv" not in toks:
            errors.append("BTLEAdvFixup.kext enabled without '-btleadv' boot-arg")
    for plugin, dependency in (("BTLEAdvFixup.kext", "BlueToolFixup.kext"),
                               ("BTLEAdvFixup.kext", "Lilu.kext"), ("SimpleHDA.kext", "Lilu.kext")):
        if {plugin, dependency} <= enabled_set and enabled_list.index(dependency) > enabled_list.index(plugin):
            errors.append(f"{plugin} must load after {dependency} in Kernel->Add")
    if "NMTrust.kext" in enabled_set:
        if "Lilu.kext" in enabled_set and enabled_list.index("NMTrust.kext") != enabled_list.index("Lilu.kext") + 1:
            errors.append("NMTrust.kext must load immediately after Lilu.kext in Kernel->Add")
        if enabled_entries[enabled_list.index("NMTrust.kext")].get("MinKernel") != "25.0.0":
            errors.append("NMTrust.kext must set MinKernel='25.0.0' (Tahoe-only)")
        if "AMFIPass.kext" not in enabled_set:
            for tok in toks:
                if tok.split("=", 1)[0] in AMFI_DISABLE_BOOT_ARG_KEYS:
                    errors.append(f"Step-2 NMTrust config must not retain AMFI-disable boot-arg '{tok}'")
    if "SimpleHDA.kext" in enabled_set:
        if "VoodooHDA_BL.kext" in enabled_set:
            errors.append("SimpleHDA.kext and VoodooHDA_BL.kext are mutually exclusive; disable one")

        if cfg.get("Kernel", {}).get("Quirks", {}).get("DisableLinkeditJettison") is not True:
            errors.append("SimpleHDA.kext requires Kernel->Quirks->DisableLinkeditJettison=True")

    v2c_set = set(V2C_ORDERED)
    if enabled_set & v2c_set:
        for req_ssdt in ("SSDT-FTSC-OFF.aml", "SSDT-TPDX.aml"):
            if req_ssdt not in acpi_enabled:
                errors.append(f"VoodooI2C enabled without required {req_ssdt} in ACPI->Add")
        if "-vi2c-force-polling" not in toks and not _gpio_ready(enabled_entries, acpi_dir, kext_dir, allow_missing_kext_dir):
            errors.append("VoodooI2C enabled without required '-vi2c-force-polling' boot-arg (or INTC1083 VoodooGPIO + SSDT-TPDX GpioInt)")
        vinput = [bp for bp in enabled_list if bp == "VoodooInput.kext" or bp.endswith("/VoodooInput.kext")]
        if len(vinput) != 1:
            errors.append(f"Expected exactly 1 enabled VoodooInput.kext, found {len(vinput)}: {vinput}")
        for k in V2C_ORDERED:
            cnt = enabled_list.count(k)
            if cnt > 1:
                errors.append(f"Duplicate enabled VoodooI2C entry ({cnt}x): {k}")
        indices = [enabled_list.index(k) for k in V2C_ORDERED if k in enabled_set]
        missing_v2c = [k for k in V2C_ORDERED if k not in enabled_set]
        if missing_v2c:
            errors.append(f"Incomplete VoodooI2C stack, missing: {missing_v2c}")
        elif indices != sorted(indices):
            errors.append(f"VoodooI2C load order violation (must be Services -> GPIO -> VoodooI2C -> HID): {indices}")
    if kext_dir is not None:
        versions = {"IntelBTPatcher.kext": "2.5.3", "BTLEAdvFixup.kext": "0.9.13", "VoodooI2C.kext": "2.9.2"}
        for name, minimum in versions.items():
            info = kext_dir / name / "Contents/Info.plist"
            if (name in enabled_set or (name == "VoodooI2C.kext" and enabled_set & v2c_set)) and info.is_file():
                raw, version = _parse_ver(info)
                if version < tuple(map(int, minimum.split("."))):
                    errors.append(f"{name} version {raw!r} < {minimum}")
    if acpi_dir is not None:
        for ap in sorted(acpi_enabled):
            _check_acpi_table(acpi_dir / ap, ap, errors)
    summary = f"enabled_kexts={len(enabled_entries)}/{max_kexts}, WriteFlash=False, ASCII/blocklist OK"
    return errors, summary

def check_nvmtl_allow(allow_path: pathlib.Path, live_path: pathlib.Path | None = None) -> tuple[list[str], str]:
    errors: list[str] = []
    if not allow_path.is_file():
        return [f"Missing nvmtl-allow.txt: {allow_path}"], ""
    raw = allow_path.read_bytes()
    if b"\r" in raw:
        errors.append(f"CR byte in {allow_path}")
    stage = "legacy"
    declared = False
    raw_lines = raw.decode("utf-8", errors="replace").split("\n")
    lines: list[str] = []
    seen_targets: dict[str, str] = {}
    wild_idx: int | None = None
    for lno, raw_ln in enumerate(raw_lines, 1):
        if len(raw_ln.encode("utf-8")) > 250:
            errors.append(f"{allow_path}:{lno}: line exceeds 250 B (C fgets(256) splits tail into active rule)")
        stripped = raw_ln.strip()
        if raw_ln != raw_ln.rstrip():
            errors.append(f"{allow_path}:{lno}: trailing whitespace breaks C strcmp() exact match on {stripped!r}")
        if not raw_ln.isprintable() or "\ufffd" in raw_ln:
            errors.append(f"{allow_path}:{lno}: invalid or non-printable policy text")
        if not stripped:
            continue
        if stripped.startswith("#"):
            if re.match(r"#\s*policy-stage\b", stripped):
                match = re.fullmatch(r"#\s*policy-stage:\s*(\S+)", stripped)
                if declared or lines:
                    errors.append(f"{allow_path}:{lno}: duplicate or misplaced policy-stage header")
                elif not match or match[1] not in NVMTL_STAGE_REQUIRED:
                    errors.append(f"{allow_path}:{lno}: unknown policy-stage in {stripped!r}")
                else:
                    stage = match[1]
                declared = True
            continue
        if raw_ln != raw_ln.lstrip():
            errors.append(f"{allow_path}:{lno}: leading whitespace before rule")
        if "#" in stripped:
            errors.append(f"{allow_path}:{lno}: inline '#' comment breaks C strcmp() exact match on {stripped!r}")
        idx = len(lines)
        lines.append(stripped)
        if stripped == "!*":
            errors.append(f"Wildcard '!*' forbidden in {allow_path} (Chromium gpu.sb blocks sysctl debug.xegfxaccelfb)")
            continue
        if stripped == "*":
            if wild_idx is not None:
                errors.append(f"Duplicate catch-all wildcard entry in {allow_path}: {stripped!r}")
            else:
                wild_idx = idx
            continue
        if any(ch in stripped for ch in "*?[]"):
            errors.append(f"Wildcard entry forbidden in {allow_path}: {stripped!r}")
        if wild_idx is not None:
            errors.append(f"Rule {stripped!r} appears after catch-all wildcard {lines[wild_idx]!r} in {allow_path} and is unreachable")
        target = stripped[1:] if stripped[0] in "-!" else stripped
        if not target or target.startswith(("-", "!", " ")):
            errors.append(f"{allow_path}:{lno}: malformed rule {stripped!r}")
        if stage == "phase1" and stripped in NVMTL_BROWSER_DENY:
            errors.append(f"{allow_path}:{lno}: phase1 retired browser rule {stripped!r}")
        if stage == "phase2" and stripped.startswith("-") and stripped not in NVMTL_PHASE2_DENY:
            errors.append(f"{allow_path}:{lno}: phase2 unexpected deny {stripped!r}")
        if stage == "phase3a" and stripped not in NVMTL_PHASE3A_DENY and stripped not in NVMTL_REQ_ALLOW:
            errors.append(f"{allow_path}:{lno}: phase3a unexpected rule {stripped!r}")
        if stage == "phase3" and stripped not in NVMTL_REQ_ALLOW:
            errors.append(f"{allow_path}:{lno}: phase3 unexpected rule {stripped!r}")
        if target in seen_targets and seen_targets[target] == stripped:
            errors.append(f"{allow_path}:{lno}: duplicate rule {stripped!r}")
        elif target in seen_targets:
            errors.append(f"Conflicting rules for {target!r} in {allow_path}: {seen_targets[target]!r} vs {stripped!r}")
        else:
            seen_targets[target] = stripped
    if wild_idx is None:
        errors.append(f"Missing catch-all wildcard '*' in {allow_path}")
    for kind, required in (("deny", NVMTL_STAGE_REQUIRED[stage]), ("allow", NVMTL_REQ_ALLOW)):
        for req in required:
            if req not in lines:
                errors.append(f"Missing required {kind} rule in {allow_path}: {req}")
    if live_path is not None:
        if not live_path.is_file():
            errors.append(f"Live nvmtl-allow.txt missing: {live_path}")
        elif live_path.read_bytes() != raw:
            errors.append(f"Live {live_path} differs from repo {allow_path}")
    return errors, f"{len(lines)} rules"

def _kc_ids(path, out, errors):
    if out is None:
        if not path.is_file():
            errors.append(f"Missing AuxKC file: {path}")
            return None
        proc = subprocess.run(["kmutil", "inspect", "-a", "x86_64", "-A", str(path)], text=True, capture_output=True)
        if proc.returncode:
            errors.append(f"kmutil inspect failed (rc={proc.returncode}): {proc.stderr.strip()}")
            return None
        out = proc.stdout
    return {line.split()[0] for line in out.splitlines() if line.strip()}


DEFAULT_AUXKC = pathlib.Path("/Library/KernelCollections/AuxiliaryKernelExtensions.kc")

def check_auxkc(ext_dir=pathlib.Path("/Library/Extensions"), auxkc_path=DEFAULT_AUXKC, kmutil_out=None):
    errors: list[str] = []
    ext_xegfx = ext_dir / "XeGfx.kext"
    if ext_xegfx.exists() or ext_xegfx.is_symlink():
        errors.append(f"{ext_xegfx} exists (XeGfx.kext must stay only in OC_ESP)")
    ids = _kc_ids(auxkc_path, kmutil_out, errors)
    if ids is None:
        return errors, ""
    wtl_found = {key for key in ids if key.startswith("org.watchthelight.")}
    if "org.watchthelight.XeGfx" in wtl_found:
        errors.append("org.watchthelight.XeGfx must NEVER be linked into AuxKC")
    if wtl_found != AUXKC_EXPECTED_WTL:
        errors.append(f"AuxKC XeGfx set mismatch: got {sorted(wtl_found)}, expected {sorted(AUXKC_EXPECTED_WTL)}")
    return errors, f"AuxKC WTL={len(wtl_found)}/{len(AUXKC_EXPECTED_WTL)}"

def _scan_gpubundles_cdhashes(bundles_dir: pathlib.Path) -> tuple[dict[str, list[str]], list[str]]:
    """Return ({cdhash_hex: [rel_paths]}, [unsigned_rel_paths]) for Mach-O dylibs/bundles."""
    hashes: dict[str, list[str]] = {}
    unsigned: list[str] = []
    for sub in NMTRUST_SCAN_SUBDIRS:
        root = bundles_dir / sub
        if not root.exists():
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(d for d in dns if d not in NMTRUST_SKIP_DIRS)
            for fn in sorted(fns):
                p = pathlib.Path(dp) / fn
                if p.is_symlink() or not p.is_file():
                    continue
                ft = subprocess.run(["/usr/bin/file", "-b", str(p)], capture_output=True, text=True, check=False).stdout
                if not ("Mach-O" in ft and ("shared library" in ft or "bundle" in ft)):
                    continue
                rel = p.relative_to(bundles_dir).as_posix()
                for arch in (["--arch", "x86_64"], []):
                    cmd = ["/usr/bin/codesign", "-dvvv", *arch, str(p)]
                    pr = subprocess.run(cmd, capture_output=True, text=True)
                    match = re.search(r"^CDHash=([0-9a-f]{40})\b", pr.stderr + "\n" + pr.stdout, re.M)
                    if not pr.returncode and match:
                        hashes.setdefault(match[1], []).append(rel)
                        break
                else:
                    unsigned.append(rel)
    return hashes, unsigned

def check_nmtrust_drift(
    bundles_dir: pathlib.Path = pathlib.Path("/Library/GPUBundles"),
    list_plist: pathlib.Path = pathlib.Path("/Library/Extensions/NMTrustList.kext/Contents/Info.plist"),
    auxkc_path: pathlib.Path = DEFAULT_AUXKC,
    kmutil_out: str | None = None,
    live_hashes: dict[str, list[str]] | None = None,
) -> tuple[list[str], str]:
    """Verify NMTrustList.kext + AuxKC cover every Mach-O in /Library/GPUBundles with no stale CDHash drift."""
    errors: list[str] = []
    if not list_plist.is_file():
        return [f"Missing NMTrustList.kext Info.plist: {list_plist} (run sudo bash subsystems/security/nmtrust-sync.sh)"], ""
    try:
        info = plistlib.loads(list_plist.read_bytes())
    except Exception as exc:
        return [f"Invalid NMTrustList Info.plist {list_plist}: {exc}"], ""
    if info.get("CFBundleIdentifier") != "com.nullmoth.NMTrustList":
        errors.append(f"NMTrustList CFBundleIdentifier mismatch: {info.get('CFBundleIdentifier')!r}")
    pers = (info.get("IOKitPersonalities") or {}).get("NMTrustList")
    if not isinstance(pers, dict):
        return [*errors, "NMTrustList Info.plist missing IOKitPersonalities.NMTrustList"], ""
    if pers.get("CFBundleIdentifier") != "com.apple.kpi.iokit":
        errors.append(f"NMTrustList personality CFBundleIdentifier must be 'com.apple.kpi.iokit' (got {pers.get('CFBundleIdentifier')!r})")
    if pers.get("IOClass") != "IOService" or pers.get("NMTrustList") is not True:
        errors.append("NMTrustList personality must declare IOClass='IOService' and NMTrustList=True")
    raw_hashes = pers.get("NMTrustCDHashes")
    if not isinstance(raw_hashes, list) or not raw_hashes:
        errors.append("NMTrustList NMTrustCDHashes array is missing or empty")
        listed_set: set[str] = set()
    else:
        listed_set = set()
        for idx, item in enumerate(raw_hashes):
            if not isinstance(item, (bytes, bytearray)) or len(item) != 20:
                errors.append(f"NMTrustList NMTrustCDHashes[{idx}] is not 20 bytes")
            else:
                listed_set.add(bytes(item).hex())
        if len(raw_hashes) > 256:
            errors.append(f"NMTrustList exceeds NMTrust 256-entry limit ({len(raw_hashes)})")
    live_map = live_hashes
    if live_map is None:
        if not bundles_dir.is_dir():
            errors.append(f"Missing GPUBundles directory: {bundles_dir}")
        live_map, unsigned = _scan_gpubundles_cdhashes(bundles_dir)
        errors.extend(f"Unsigned Mach-O in GPUBundles cannot be whitelisted by NMTrust: {u}" for u in unsigned)
    if not live_map:
        errors.append(f"No signed Mach-O binaries found under {bundles_dir}")
    else:
        missing = sorted(h for h in live_map if h not in listed_set)
        if missing:
            samples = [f"{live_map[h][0]} ({h[:12]})" for h in missing[:5]]
            errors.append(
                f"NMTrust CDHash drift: {len(missing)} live GPUBundles hash(es) missing from NMTrustList.kext "
                f"(run sudo bash subsystems/security/nmtrust-sync.sh): {', '.join(samples)}"
            )
    if kmutil_out is None and auxkc_path.is_file() and auxkc_path.stat().st_mtime < list_plist.stat().st_mtime:
        errors.append(f"AuxKC ({auxkc_path}) is older than {list_plist}; run sudo bash subsystems/security/nmtrust-sync.sh")
    ids = _kc_ids(auxkc_path, kmutil_out, errors)
    if ids is not None and "com.nullmoth.NMTrustList" not in ids:
        errors.append("AuxKC missing com.nullmoth.NMTrustList (run sudo bash subsystems/security/nmtrust-sync.sh)")
    return errors, f"NMTrustList={len(listed_set)} hashes, live={len(live_map)} covered"

def _strip_comment(line: str, suffix: str) -> str:
    """Quote-aware single-line comment stripper for shell, Python, and YAML."""
    in_sq = in_dq = esc = False
    for i, ch in enumerate(line):
        if esc:
            esc = False
            continue
        if ch == "\\" and not in_sq:
            esc = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            if i == 0 or line[i - 1] in " \t;(&|":
                return line[:i]
    return line

def _patch_code(lines, prefixes="+"):
    added = "\n".join(ln[1:] for ln in lines if ln.startswith(prefixes) and not ln.startswith("+++"))
    return C_COMMENT_RE.sub("", added)

def _check_patches_git_format(patch_paths, errors):
    def inspect(paths):
        return subprocess.run(["git", "apply", "--numstat", "--", *paths], capture_output=True, text=True)
    if patch_paths and inspect(patch_paths).returncode:
        for p in patch_paths:
            one = inspect([p])
            if one.returncode:
                msg = (one.stderr or one.stdout).strip() or "invalid unified diff"
                errors.append(f"{p.name}: invalid patch format ({msg.splitlines()[0]})")

def _check_wifi_patch(patch_path: pathlib.Path, errors: list[str]) -> None:
    if not patch_path.is_file():
        errors.append(f"Missing required Wi-Fi patch: {patch_path}")
        return
    raw_lines = patch_path.read_text(encoding="utf-8", errors="replace").splitlines()
    added_code = _patch_code(raw_lines)
    if re.search(r"ring->cur(?:\s*\+\s*1\s*\)?)?\s*%\s*(?:ring->)?ring_count", added_code):
        errors.append(f"{patch_path.name}: forbidden Gen3 TX regression 'ring->cur % ring_count' (LMAC 0x1094)")
    # Post-image reconstruction (keeps '+' and context ' ' lines) catches 'return 256' even when signature is context.
    post_code = _patch_code(raw_lines, ("+", " "))
    if re.search(r"getTxQueueSize\s*\([^)]*\)[^{;]*\{[^}]*return\s+(?:256|0x100|IWX_DEFAULT_QUEUE_SIZE)\b", post_code, re.S):
        errors.append(f"{patch_path.name}: forbidden Gen3 TX regression getTxQueueSize()=256 (must stay 0x10000)")

def _check_patch_hacks(patch_path: pathlib.Path, errors: list[str], lines: list[str] | None = None) -> None:
    if lines is None:
        if not patch_path.is_file():
            return
        lines = patch_path.read_text(encoding="utf-8", errors="replace").splitlines()
    code = _patch_code(lines)
    if not _might_have_builder_forbidden(code):
        return
    for ln in code.splitlines():
        if ln.lstrip().startswith("#"):
            continue
        _check_builder_line(ln, patch_path.name, errors)

def check_vendor(vendor_dir: pathlib.Path) -> tuple[list[str], str]:
    errors: list[str] = []
    if not vendor_dir.is_dir():
        return [f"Missing vendor directory: {vendor_dir}"], ""
    count = 0
    for p in sorted(vendor_dir.rglob("*")):
        if not p.is_file():
            continue
        count += 1
        if p.name in LEGACY_BLOCKLIST_ARCHIVES:
            errors.append(f"Quarantined legacy archive present: {p.relative_to(vendor_dir)}")
    return errors, f"{count} vendor files checked"

def check_public_privacy(plist_path: pathlib.Path) -> tuple[list[str], str]:
    """Ensure the public template config.plist never carries live SMBIOS serials or ROM."""
    errors: list[str] = []
    if not plist_path.is_file():
        return [f"Missing template plist: {plist_path}"], ""
    try:
        cfg = plistlib.loads(plist_path.read_bytes())
    except Exception as exc:
        return [f"Invalid plist {plist_path}: {exc}"], ""
    gen = cfg.get("PlatformInfo", {}).get("Generic", {})
    for field, zero_val in PUBLIC_ZERO_SMBIOS.items():
        got = gen.get(field)
        if got != zero_val:
            errors.append(f"{plist_path.name}: PlatformInfo.Generic.{field} must be zeroed in public repo (got non-zero value)")
    return errors, "SMBIOS zeroed"

def _repo_file(root, rel):
    if not isinstance(rel, str) or pathlib.Path(rel).is_absolute() or ".." in pathlib.Path(rel).parts:
        return False
    try:
        path = (root / rel).resolve(strict=True)
        return path.is_relative_to(root.resolve()) and path.is_file()
    except (OSError, RuntimeError, ValueError):
        return False

def check_manifest(repo_root: pathlib.Path) -> tuple[list[str], str]:
    errors: list[str] = []
    manifest_path = repo_root / "platform/manifest.json"
    if not manifest_path.is_file():
        return [f"Missing architecture manifest: {manifest_path}"], ""
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"Invalid JSON in {manifest_path}: {exc}"], ""
    schema_ver = data.get("schema_version") if isinstance(data, dict) else None
    if not isinstance(data, dict) or schema_ver not in (1, 2):
        return [f"{manifest_path}: expected object with schema_version in (1, 2)"], ""
    req_keys = ("platform", "layers", "upstreams", "patches") + (("components",) if schema_ver >= 2 else ())
    for req_key in req_keys:
        if not isinstance(data.get(req_key), dict):
            errors.append(f"manifest: missing or invalid section '{req_key}'")
    if errors:
        return errors, ""
    l1 = data["layers"].get("L1_sealed_os_base", {})
    if l1.get("ssv_sealed") is not True:
        errors.append("manifest: L1_sealed_os_base.ssv_sealed must be true")
    declared_patches: set[str] = set()
    for group, items in data["patches"].items():
        if not isinstance(items, list) or not items:
            errors.append(f"manifest: patches.{group} must be a non-empty list")
            continue
        group_seen: set[str] = set()
        for rel in items:
            if not isinstance(rel, str) or not rel.endswith(".patch"):
                errors.append(f"manifest: patches.{group} contains non-patch entry {rel!r}")
                continue
            if rel in group_seen:
                errors.append(f"manifest: duplicate patch entry '{rel}' in patches.{group}")
            group_seen.add(rel)
            declared_patches.add(rel)
            if not _repo_file(repo_root, rel):
                errors.append(f"manifest: missing patch file '{rel}' (listed in patches.{group})")
    for uname, info in data["upstreams"].items():
        if not isinstance(info, dict) or not isinstance(info.get("rev"), str) or not info["rev"].strip():
            errors.append(f"manifest: upstreams.{uname} missing rev")
    comps = data.get("components") if isinstance(data.get("components"), dict) else {}
    seen_scripts: dict[str, str] = {}
    for bucket in ("active_builders", "legacy_rollback_builders"):
        entries = comps.get(bucket, {})
        if not isinstance(entries, dict):
            errors.append(f"manifest: components.{bucket} must be an object")
            continue
        for cname, meta in entries.items():
            script = meta.get("script") if isinstance(meta, dict) else None
            if not _repo_file(repo_root, script):
                errors.append(f"manifest: missing component script '{script}' (components.{bucket}.{cname})")
                continue
            if script in seen_scripts:
                errors.append(f"manifest: duplicate component script '{script}' in {bucket} and {seen_scripts[script]}")
            seen_scripts[script] = bucket
            if isinstance(meta, dict) and isinstance(meta.get("upstreams"), list):
                for uname in meta["upstreams"]:
                    if uname not in data["upstreams"]:
                        errors.append(f"manifest: unknown upstream '{uname}' in components.{bucket}.{cname}")
    comp_count = len(seen_scripts)
    extra = f" + {comp_count} builders" if comp_count else ""
    return errors, f"v{schema_ver}: {len(declared_patches)} patches + {len(data['upstreams'])} upstreams{extra} OK"

def check_repo(repo_root: pathlib.Path, max_kexts: int = 28) -> tuple[list[str], str]:
    oc = repo_root / "efi/reference/OC"
    cfg = oc / "config.plist"
    plist_errors, _ = check_plist(cfg, oc / "ACPI", max_kexts=max_kexts, allow_missing_kext_dir=True)
    errors = [f"efi/reference: {e}" for e in plist_errors]
    errors.extend(f"public-privacy: {e}" for e in check_public_privacy(cfg)[0])
    errors.extend(check_nvmtl_allow(repo_root / "subsystems/security/nvmtl-allow.txt")[0])
    if (repo_root / "platform").is_dir():
        errors.extend(check_manifest(repo_root)[0])
    _check_wifi_patch(repo_root / "subsystems/wireless/patches/tahoe-ax201.patch", errors)
    if (repo_root / ".git").exists():
        git = ["git", "-C", str(repo_root)]
        files = subprocess.check_output([*git, "ls-files", "-z", "--cached", "--others", "--exclude-standard"])
        rel_files = os.fsdecode(files).split("\0")
        ignored = "subsystems/input/touchpad/build_voodooi2c/"
        if subprocess.run([*git, "check-ignore", "-q", ignored]).returncode:
            errors.append(f"{ignored} is not gitignored")
    else:
        rel_files = [p.relative_to(repo_root).as_posix() for p in repo_root.rglob("*") if p.is_file() and ".git" not in p.parts]
    lf_n = 0
    patch_files: list[pathlib.Path] = []
    for rel in rel_files:
        p = repo_root / rel
        if p.is_symlink() and not _repo_file(repo_root, rel):
            errors.append(f"broken or out-of-repository symlink: {rel}")
            continue
        if not p.is_file():
            continue
        if p.name in LEGACY_BLOCKLIST_ARCHIVES:
            errors.append(f"Quarantined legacy archive in repo: {rel}")
        suf = p.suffix
        if rel == "flmh":
            suf = ".py"
        elif rel.startswith(".githooks/") and not suf:
            suf = ".sh"
        if suf not in _TEXT_SCAN_EXTS:
            continue
        raw = p.read_bytes()
        if b"\x00" in raw:
            if suf == ".patch":
                _check_patch_hacks(p, errors)
            errors.append(f"NUL byte in text file {rel}")
            continue
        if suf in LF_EXTS:
            lf_n += 1
            if b"\r" in raw:
                errors.append(f"CR byte in {rel}")
        text = raw.decode("utf-8", errors="replace")
        lines: list[str] | None = None
        if suf == ".patch":
            lines = text.splitlines()
            _check_patch_hacks(p, errors, lines=lines)
            if not any(ln.startswith("@@ ") for ln in lines):
                errors.append(f"{p.name}: no unified diff hunks found")
            else:
                patch_files.append(p)
        builder = (suf == ".py" and not p.name.startswith("test_") and
                   rel.startswith(("subsystems/wireless/", "subsystems/display-kms/", "subsystems/input/", "subsystems/cpu-pm/"))
                   and _might_have_builder_forbidden(text))
        danger = (suf in DANGER_EXTS and not p.name.startswith("test_") and p.name != "check_invariants.py"
                  and any(tok in text for tok in ("disk0s1", "spindump", "stackshot", "fs_usage")))
        privacy = suf in PRIVACY_EXTS and _might_have_privacy_issue(text)
        home = suf in PATH_EXTS and _HOME_PATH_LITERAL in text
        if not (builder or danger or privacy or home):
            continue
        for ln, line in enumerate(lines or text.splitlines(), 1):
            loc = f"{rel}:{ln}"
            if privacy:
                for label, rx in SECRET_TOKEN_RES:
                    if rx.search(line):
                        errors.append(f"{loc}: public-privacy forbidden {label}")
                if any(m[0].lower() not in BENIGN_MACS for m in REAL_MAC_RE.finditer(line)):
                    errors.append(f"{loc}: public-privacy possible hardware MAC")
            if home and HOME_PATH_RE.search(line):
                errors.append(f"{loc}: hardcoded user path")
            if builder or danger:
                code = _strip_comment(line, suf)
                if builder:
                    _check_builder_line(code, loc, errors)
                if danger and DANGER_DISK0S1_RE.search(code):
                    errors.append(f"{loc}: executable reference to Windows ESP disk0s1 forbidden")
                if danger and (match := DANGER_NMI_SAMPLE_RE.search(code)):
                    errors.append(f"{loc}: {match[0]} forbidden (triggers CPU0 NMI panic on FLMH)")

    _check_patches_git_format(patch_files, errors)
    return errors, f"efi/reference + manifest + nvmtl-allow + wifi-patch + {lf_n} LF files OK"

def _emit(errors: list[str], summary: str, label: str) -> int:
    if errors:
        print(f"FAIL: {label}:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(f"PASS: {label} ({summary})")
    return 0

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    commands = {"repo": check_repo, "manifest": check_manifest, "vendor": check_vendor, "privacy": check_public_privacy,
                "plist": check_plist, "auxkc": check_auxkc, "nmtrust-drift": check_nmtrust_drift, "nvmtl-allow": check_nvmtl_allow}
    cli = {name: sub.add_parser(name) for name in commands}
    for name in ("repo", "manifest"):
        cli[name].add_argument("repo_root", type=pathlib.Path, nargs="?", default=pathlib.Path(__file__).resolve().parents[2])
    for name in ("repo", "plist"):
        cli[name].add_argument("--max-kexts", type=int, default=os.getenv("MAX_ENABLED_KEXTS", "28"))
    cli["plist"].add_argument("cfg_path", type=pathlib.Path)
    cli["plist"].add_argument("--allow-missing-kext-dir", action="store_true")
    cli["privacy"].add_argument("plist_path", type=pathlib.Path)
    cli["vendor"].add_argument("vendor_dir", type=pathlib.Path)
    cli["nvmtl-allow"].add_argument("allow_path", type=pathlib.Path)
    cli["nvmtl-allow"].add_argument("--live", dest="live_path", type=pathlib.Path)
    for name in ("auxkc", "nmtrust-drift"):
        cli[name].add_argument("--auxkc", dest="auxkc_path", type=pathlib.Path, default=argparse.SUPPRESS)
    for name, flags in (("plist", ("--acpi-dir", "--kext-dir")), ("auxkc", ("--ext-dir",)),
                        ("nmtrust-drift", ("--bundles-dir", "--list-plist"))):
        for flag in flags:
            cli[name].add_argument(flag, type=pathlib.Path, default=argparse.SUPPRESS)
    args = vars(parser.parse_args(argv))
    cmd = args.pop("cmd")
    return _emit(*commands[cmd](**args), cmd)

if __name__ == "__main__":
    raise SystemExit(main())
