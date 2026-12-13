#!/usr/bin/env python3
"""Single-source-of-truth deterministic invariant checker for FLMH-XX-PCB (macOS 26 Tahoe).

Enforces OpenCore config/ACPI/kext red lines, nvmtl-allow.txt policy, AuxKC boundaries,
static script hygiene, Wi-Fi Gen3 TX-ring guardrails, and legacy blocklist across
local checks, live OC_ESP verify-esp, and GitHub Actions CI.
"""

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
    "Lilu.kext",
    "VirtualSMC.kext",
    "SMCBatteryManager.kext",
    "CpuTscSync.kext",
    "RestrictEvents.kext",
    "NVMeFix.kext",
    "MCEReporterDisabler.kext",
    "UEFIGraphicsFB.kext",
    "VoodooPS2Controller.kext",
    "VoodooPS2Controller.kext/Contents/PlugIns/VoodooInput.kext",
    "VoodooPS2Controller.kext/Contents/PlugIns/VoodooPS2Keyboard.kext",
    "AirportItlwm-Tahoe.kext",
    "XeGfx.kext",
)

AMFI_DISABLE_BOOT_ARG_KEYS = frozenset({
    "amfi",
    "amfi_get_out_of_my_way",
    "amfi_allow_any_signature",
    "cs_enforcement_disable",
    "amfi_disable_library_validation",
})

NMTRUST_SCAN_SUBDIRS = (
    "XeMTLDriver.bundle",
    "xemtl",
    "NVMTLDriver.bundle",
    "nvmtl",
)
NMTRUST_SKIP_DIRS = frozenset({"aircache", "spvcache", "mesa-ro"})

BANNED_KEXTS = {
    "CpuTopologyRebuild.kext": "Hangs on Meteor Lake BSP=APIC 32 topology",
    "ForbiddenItlwm.kext": "Superseded by AirportItlwm-Tahoe (stock ForbiddenItlwm lacks MTL MA-B0 API 83 MLD)",
    "AppleALC.kext": "Embedded inside SimpleHDA.kext 1.0.3+; do not duplicate",
}
LIVE_BANNED_KEXTS = {
    "IntelSpeedShiftEPP.kext": "Causes mp_rv_action 15/16 panics under XeGfx GuC IRQs (47ab975)",
}
LIVE_BANNED_BOOT_ARG_PREFIXES = ("issepp_",)
LIVE_BANNED_BOOT_ARGS = {
    "xegfxagdc_fbcapex": "Dead pre-KMS XeGfxAGDC boot-arg (unused under KMS -xedisp=1)",
    "xegfxaccel_gpufb": "Dead pre-KMS XeGfxAccel boot-arg (unused under KMS -xedisp=1)",
    "xegfx_gt_min": "Dead pre-KMS XeGfx SLPC boot-arg (unused under KMS XeGfx 0.0.44)",
    "vi2c-idle-ms": "Dead VoodooI2C polling boot-arg (native GPIO IRQ active via INTC1083 + SSDT-TPDX)",
}
LPE_BANNED_APIC_IDS = frozenset({64, 66})

BANNED_BOOT_ARGS = {
    "-ctrfixcnt": "Blocked on Meteor Lake BSP=APIC 32 topology",
}

V2C_ORDERED = (
    "VoodooI2C.kext/Contents/PlugIns/VoodooI2CServices.kext",
    "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext",
    "VoodooI2C.kext",
    "VoodooI2CHID.kext",
)

LEGACY_BLOCKLIST_ARCHIVES = {
    "IntelBluetoothFirmware.zip",
    "BTLEAdvFixup-0.9.9-Tahoe.zip",
    "ForbiddenItlwm-0.7.0-beta.1-Tahoe.zip",
    "AppleALC-RELEASE.zip",
    "SimpleHDA-RELEASE.zip",
    "VoodooHDA.kext-368.zip",
    "XeGfxIntelFB-0.10.zip",
}

# DIY kernel/display hacks that must never re-enter the tree (2026-12-02 scaler incident).
# Matches added lines in .patch files and any source under the subsystem build trees.
DIY_SCALER_RES = (
    re.compile(r"\bPS_CTRL\b"),
    re.compile(r"\bPS_WIN_SZ\b"),
    re.compile(r"\bPS_WIN_POS\b"),
    re.compile(r"\bPS_PWR_GATE\b"),
)
NVMTL_FORBIDDEN_RES = (
    re.compile(r"_optShadow"),
    re.compile(r"opt_resolve"),
    re.compile(r"Image\s*Arena", re.I),
    re.compile(r"image_arena"),
)

REQUIRED_BOOT_ARGS_PRESENT = (
    "xegfx.nvram_trace=0",
    "xegfx.irqoff_check=0",
    "itlwm_mtl_internal_aux=1",
    "itlwm_he=1",
)
LIVE_REQUIRED_BOOT_ARGS_PRESENT = ("-xedisp=1",)

NVMTL_REQ_DENY = (
    "-com.apple.WebKit.GPU",
    "-com.apple.WebKit.WebContent",
    "-Safari",
    "-VTDecoderXPCService",
    "-VTEncoderXPCService",
    "-iconservicesagent",
    "-iconservicesd",
    "-Dock",
)
NVMTL_REQ_ALLOW = (
    "!WindowServer",
    "!loginwindow",
    "!Terminal",
    "!WallpaperAgent",
    "!WallpaperImageExtension",
    "!WallpaperVideoExtension",
)

AUXKC_EXPECTED_WTL = {
    "org.watchthelight.XeGfxAccel",
    "org.watchthelight.XeGfxAGDC",
    "org.watchthelight.XeGfxDisplay",
    "org.watchthelight.XeGfxIntelFB",
}

HOME_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/" + "User" + r"s/[A-Za-z0-9._-]+")
DANGER_DISK0S1_RE = re.compile(r"\bdisk0s1\b")
DANGER_SPINDUMP_RE = re.compile(r"\bspindump\b")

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

LF_EXTS = {".sh", ".py", ".md", ".dsl", ".patch", ".yml", ".yaml"}
PATH_EXTS = {".sh", ".py", ".md", ".yml", ".yaml"}
DANGER_EXTS = {".sh", ".py", ".yml", ".yaml"}
PRIVACY_EXTS = {".sh", ".py", ".md", ".dsl", ".patch", ".yml", ".yaml", ".json", ".txt", ".plist"}
_TEXT_SCAN_EXTS = LF_EXTS | PATH_EXTS | DANGER_EXTS | PRIVACY_EXTS
VER_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?")
C_COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
HUNK_HDR_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_PRIVACY_LITERAL_NEEDLES = (
    "gh" + "p_",
    "gh" + "o_",
    "github_" + "pat_",
    "AK" + "IA",
    "PRIVATE KEY-----",
)
_NOTION_PRE_RE = re.compile(r"not" + r"ion\.(?:so|com)/", re.I)
_MAC_PRE_RE = re.compile(r"[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}")
_HOME_PATH_LITERAL = "/" + "User" + "s/"
_BUILDER_FORBIDDEN_FAST_RE = re.compile(
    r"\bPS_(?:CTRL|WIN_SZ|WIN_POS|PWR_GATE)\b|_optShadow|opt_resolve|(?i:Image\s*Arena)|image_arena"
)


def _might_have_privacy_issue(text: str) -> bool:
    for needle in _PRIVACY_LITERAL_NEEDLES:
        if needle in text:
            return True
    if "not" in text.lower() and _NOTION_PRE_RE.search(text):
        return True
    if ":" in text and _MAC_PRE_RE.search(text):
        return True
    return False


def _might_have_builder_forbidden(text: str) -> bool:
    return (
        "PS_" in text
        or "_optShadow" in text
        or "opt_resolve" in text
        or "image_arena" in text
        or ("arena" in text.lower() and _BUILDER_FORBIDDEN_FAST_RE.search(text) is not None)
    )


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


def check_plist(
    cfg_path: pathlib.Path,
    acpi_dir: pathlib.Path | None = None,
    kext_dir: pathlib.Path | None = None,
    max_kexts: int = 28,
    allow_missing_kext_dir: bool = False,
) -> tuple[list[str], str]:
    # Phase 2 (Issue #42): the pre-KMS quarantine / legacy-golden escape hatches are gone.  The
    # checks they used to bypass stay on unconditionally.
    allow_quarantined = False
    allow_legacy_golden = False
    errors: list[str] = []
    if not cfg_path.is_file():
        return [f"Missing config.plist: {cfg_path}"], ""
    try:
        cfg = plistlib.loads(cfg_path.read_bytes())
    except Exception as exc:
        return [f"Invalid plist {cfg_path}: {exc}"], ""

    _check_ascii_comments(cfg, errors)

    if cfg.get("NVRAM", {}).get("WriteFlash") is not False:
        errors.append(f"NVRAM->WriteFlash must be False (got {cfg.get('NVRAM', {}).get('WriteFlash')!r})")

    if not allow_legacy_golden:
        ui_add = cfg.get("NVRAM", {}).get("Add", {}).get(NVRAM_APPLE_UI_GUID, {})
        if ui_add.get("UIScale") != b"\x02":
            errors.append(
                f"NVRAM->Add->{NVRAM_APPLE_UI_GUID}->UIScale must be <02> (got {ui_add.get('UIScale')!r})"
            )
        ui_del = cfg.get("NVRAM", {}).get("Delete", {}).get(NVRAM_APPLE_UI_GUID, [])
        if "UIScale" not in ui_del:
            errors.append(f"NVRAM->Delete->{NVRAM_APPLE_UI_GUID} must include 'UIScale'")
        uefi_uiscale = cfg.get("UEFI", {}).get("Output", {}).get("UIScale")
        if uefi_uiscale != -1:
            errors.append(f"UEFI->Output->UIScale must be -1 when NVRAM UIScale is set (got {uefi_uiscale!r})")

    boot_args = str(cfg.get("NVRAM", {}).get("Add", {}).get(NVRAM_BOOT_GUID, {}).get("boot-args", ""))
    toks = boot_args.split()
    kv_effective: dict[str, str] = {}
    for tok in toks:
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv_effective[k] = v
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
        errors.append(
            "UEFIGraphicsFB.kext must be disabled when xegfx.s0ix_pm=1 is active "
            "(orphaned IONDRVFramebuffer holds fWsWait=1 and blocks native Clamshell Sleep + 30s/90s sleep acks)"
        )

    if "AMFIPass.kext" not in enabled_set and "NMTrust.kext" not in enabled_set:
        errors.append("Required AMFI trust kext missing or disabled: enable AMFIPass.kext or NMTrust.kext")

    # -s0ixd3 / -s0ixl12noclkpm are only safe with the FLMH-patched S0ixStandby (display + SimpleHDA D3 guard); the
    # stock build has the same CFBundleVersion, so the binary marker is the only way to tell them apart.
    s0ix_flmh_args = [a for a in ("-s0ixd3", "-s0ixl12noclkpm") if a in toks]
    if s0ix_flmh_args:
        s0ix_entry = next((e for e in enabled_entries if e.get("BundlePath") == "S0ixStandby.kext"), None)
        if s0ix_entry is None:
            errors.append(f"boot-args {' '.join(s0ix_flmh_args)} need an enabled S0ixStandby.kext (FLMH-patched)")
        elif kext_dir is not None:
            exe = kext_dir / "S0ixStandby.kext" / str(s0ix_entry.get("ExecutablePath") or "Contents/MacOS/S0ixStandby")
            if exe.is_file() and b"s0ixl12noclkpm" not in exe.read_bytes():
                errors.append(
                    f"boot-args {' '.join(s0ix_flmh_args)} with a stock S0ixStandby ({exe}): it puts SimpleHDA "
                    "(00:1f.3) into D3hot; install the FLMH-patched build (subsystems/power-s0ix/patch/s0ix-mtl-flmh.patch)"
                )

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
        if (not allow_quarantined) and bp in BANNED_KEXTS:
            errors.append(f"Banned kext enabled ({bp}): {BANNED_KEXTS[bp]}")
        if (not allow_quarantined) and (not allow_legacy_golden) and bp in LIVE_BANNED_KEXTS:
            errors.append(f"Banned kext enabled ({bp}): {LIVE_BANNED_KEXTS[bp]}")

    req_boot_args = (
        REQUIRED_BOOT_ARGS_PRESENT
        if allow_legacy_golden
        else (*REQUIRED_BOOT_ARGS_PRESENT, *LIVE_REQUIRED_BOOT_ARGS_PRESENT)
    )
    for req in req_boot_args:
        rk, rv = req.split("=", 1)
        if kv_effective.get(rk) != rv:
            errors.append(f"Missing or overridden required boot-arg '{req}'")
    if not allow_quarantined:
        for arg, reason in BANNED_BOOT_ARGS.items():
            if arg in toks:
                errors.append(f"Banned boot-arg '{arg}' present: {reason}")
        if not allow_legacy_golden:
            for tok in toks:
                tkey = tok.split("=", 1)[0]
                if any(tok.startswith(pfx) for pfx in LIVE_BANNED_BOOT_ARG_PREFIXES):
                    errors.append(f"Banned boot-arg '{tok}' present (companion of banned kext)")
                elif tkey in LIVE_BANNED_BOOT_ARGS:
                    errors.append(f"Dead boot-arg '{tok}' present: {LIVE_BANNED_BOOT_ARGS[tkey]}")

    acpi_enabled = {str(a.get("Path", "")) for a in cfg.get("ACPI", {}).get("Add", []) if a.get("Enabled") is True}
    if "APIC-FLMH-BSP0.aml" not in acpi_enabled:
        errors.append("Required MADT table 'APIC-FLMH-BSP0.aml' missing or disabled in ACPI->Add")

    if (not allow_quarantined) and ("IntelBTPatcher.kext" in enabled_set):
        if "BTLEAdvFixup.kext" in enabled_set:
            errors.append("IntelBTPatcher.kext and BTLEAdvFixup.kext are mutually exclusive (Tahoe double-hook panic)")
        if "-btleadv" in toks:
            errors.append("boot-arg '-btleadv' must not be set while IntelBTPatcher.kext is enabled")
        if kext_dir is not None:
            btp_plist = kext_dir / "IntelBTPatcher.kext/Contents/Info.plist"
            if btp_plist.is_file():
                ver_str, ver = _parse_ver(btp_plist)
                if ver < (2, 5, 3):
                    errors.append(f"IntelBTPatcher.kext version {ver_str!r} < 2.5.3 unsupported on Tahoe")

    if (not allow_quarantined) and ("BTLEAdvFixup.kext" in enabled_set):
        if "BlueToolFixup.kext" in enabled_set and enabled_list.index("BlueToolFixup.kext") > enabled_list.index("BTLEAdvFixup.kext"):
            errors.append("BTLEAdvFixup.kext must load after BlueToolFixup.kext in Kernel->Add")
        if "Lilu.kext" in enabled_set and enabled_list.index("Lilu.kext") > enabled_list.index("BTLEAdvFixup.kext"):
            errors.append("BTLEAdvFixup.kext must load after Lilu.kext in Kernel->Add")
        if "-btleadv" not in toks:
            errors.append("BTLEAdvFixup.kext enabled without '-btleadv' boot-arg")
        if kext_dir is not None:
            btla_plist = kext_dir / "BTLEAdvFixup.kext/Contents/Info.plist"
            if btla_plist.is_file():
                ver_str, ver = _parse_ver(btla_plist)
                if ver < (0, 9, 13):
                    errors.append(
                        f"BTLEAdvFixup.kext version {ver_str!r} < 0.9.13 lacks AX201 EP0 burst-cap & Tahoe 25G342 fixes"
                    )

    if (not allow_quarantined) and ("NMTrust.kext" in enabled_set):
        if "Lilu.kext" in enabled_set:
            i_lilu = enabled_list.index("Lilu.kext")
            i_nm = enabled_list.index("NMTrust.kext")
            if i_nm != i_lilu + 1:
                errors.append(
                    f"NMTrust.kext must load immediately after Lilu.kext in Kernel->Add (Lilu={i_lilu}, NMTrust={i_nm})"
                )
        nm_entry = next(e for e in enabled_entries if str(e.get("BundlePath", "")) == "NMTrust.kext")
        if str(nm_entry.get("MinKernel", "")) != "25.0.0":
            errors.append(
                f"NMTrust.kext must set MinKernel='25.0.0' (Tahoe-only, got {nm_entry.get('MinKernel')!r})"
            )
        if "AMFIPass.kext" not in enabled_set:
            for tok in toks:
                tkey = tok.split("=", 1)[0]
                if tkey in AMFI_DISABLE_BOOT_ARG_KEYS:
                    errors.append(
                        f"Step-2 NMTrust config (AMFIPass.kext disabled) must not retain AMFI-disable boot-arg '{tok}'"
                    )

    if (not allow_quarantined) and ("SimpleHDA.kext" in enabled_set):
        if "VoodooHDA_BL.kext" in enabled_set:
            errors.append("SimpleHDA.kext and VoodooHDA_BL.kext are mutually exclusive; disable one")
        if "Lilu.kext" in enabled_set and enabled_list.index("Lilu.kext") > enabled_list.index("SimpleHDA.kext"):
            errors.append("SimpleHDA.kext must load after Lilu.kext in Kernel->Add")
        if cfg.get("Kernel", {}).get("Quirks", {}).get("DisableLinkeditJettison") is not True:
            errors.append("SimpleHDA.kext requires Kernel->Quirks->DisableLinkeditJettison=True")

    v2c_set = set(V2C_ORDERED)
    if (not allow_quarantined) and (enabled_set & v2c_set):
        for req_ssdt in ("SSDT-FTSC-OFF.aml", "SSDT-TPDX.aml"):
            if req_ssdt not in acpi_enabled:
                errors.append(f"VoodooI2C enabled without required {req_ssdt} in ACPI->Add")
        if "-vi2c-force-polling" not in toks:
            gpio_bp = "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext"
            gpio_entry = next((e for e in enabled_entries if str(e.get("BundlePath", "")) == gpio_bp), None)
            gpio_exec = str(gpio_entry.get("ExecutablePath", "")) if gpio_entry else ""
            has_mtl_gpio_irq = bool(gpio_entry and gpio_exec)
            if has_mtl_gpio_irq:
                has_mtl_gpio_irq = False
                if acpi_dir is not None:
                    tpdx_aml = acpi_dir / "SSDT-TPDX.aml"
                    if tpdx_aml.is_file():
                        has_mtl_gpio_irq = _has_valid_mtl_gpioint_aml(tpdx_aml.read_bytes())
            if has_mtl_gpio_irq:
                if kext_dir is None:
                    if not allow_missing_kext_dir:
                        has_mtl_gpio_irq = False
                else:
                    gpio_root = kext_dir / gpio_bp
                    gpio_plist = gpio_root / "Contents/Info.plist"
                    gpio_bin = gpio_root / gpio_exec
                    if gpio_plist.is_file() and gpio_bin.is_file() and gpio_bin.stat().st_size > 0:
                        ginfo = plistlib.loads(gpio_plist.read_bytes())
                        pers = ginfo.get("IOKitPersonalities", {})
                        has_mtl_gpio_irq = any(
                            "INTC1083" in (p.get("IONameMatch") or [])
                            for p in pers.values()
                            if isinstance(p, dict)
                        )
                    else:
                        has_mtl_gpio_irq = False
            if not has_mtl_gpio_irq:
                errors.append(
                    "VoodooI2C enabled without required '-vi2c-force-polling' boot-arg "
                    "(or INTC1083 VoodooGPIO + SSDT-TPDX GpioInt)"
                )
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
            v2c_plist = kext_dir / "VoodooI2C.kext/Contents/Info.plist"
            if v2c_plist.is_file():
                ver_str, ver = _parse_ver(v2c_plist)
                if ver < (2, 9, 2):
                    errors.append(f"VoodooI2C.kext version {ver_str!r} < 2.9.2 lacks Tahoe #589 metaCast fix")

    if acpi_dir is not None:
        for a in cfg.get("ACPI", {}).get("Add", []):
            if a.get("Enabled") is True:
                ap = str(a.get("Path", ""))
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
    raw_lines = raw.decode("utf-8", errors="replace").splitlines()
    lines: list[str] = []
    seen_targets: dict[str, str] = {}
    wild_idx: int | None = None
    for lno, raw_ln in enumerate(raw_lines, 1):
        if len(raw_ln.encode("utf-8")) > 250:
            errors.append(f"{allow_path}:{lno}: line exceeds 250 B (C fgets(256) splits tail into active rule)")
        stripped = raw_ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw_ln != raw_ln.rstrip(" \t"):
            errors.append(f"{allow_path}:{lno}: trailing whitespace breaks C strcmp() exact match on {stripped!r}")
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
        if "*" in stripped:
            errors.append(f"Wildcard entry forbidden in {allow_path}: {stripped!r}")
        if wild_idx is not None:
            errors.append(f"Rule {stripped!r} appears after catch-all wildcard {lines[wild_idx]!r} in {allow_path} and is unreachable")
        target = stripped[1:] if stripped[0] in "-!" else stripped
        if target in seen_targets and seen_targets[target] != stripped:
            errors.append(f"Conflicting rules for {target!r} in {allow_path}: {seen_targets[target]!r} vs {stripped!r}")
        else:
            seen_targets[target] = stripped
    line_set = set(lines)
    for req in NVMTL_REQ_DENY:
        if req not in line_set:
            errors.append(f"Missing required deny rule in {allow_path}: {req}")
    for req in NVMTL_REQ_ALLOW:
        if req not in line_set:
            errors.append(f"Missing required allow rule in {allow_path}: {req}")
    if live_path is not None:
        if not live_path.is_file():
            errors.append(f"Live nvmtl-allow.txt missing: {live_path}")
        elif live_path.read_bytes() != raw:
            errors.append(f"Live {live_path} differs from repo {allow_path}")
    return errors, f"{len(lines)} rules"


def check_auxkc(
    ext_dir: pathlib.Path = pathlib.Path("/Library/Extensions"),
    auxkc_path: pathlib.Path = pathlib.Path("/Library/KernelCollections/AuxiliaryKernelExtensions.kc"),
    kmutil_out: str | None = None,
) -> tuple[list[str], str]:
    errors: list[str] = []
    ext_xegfx = ext_dir / "XeGfx.kext"
    if ext_xegfx.exists() or ext_xegfx.is_symlink():
        errors.append(f"{ext_xegfx} exists (XeGfx.kext must stay only in OC_ESP)")
    out = kmutil_out
    if out is None:
        if not auxkc_path.is_file():
            errors.append(f"Missing AuxKC file: {auxkc_path}")
            return errors, ""
        proc = subprocess.run(
            ["kmutil", "inspect", "-a", "x86_64", "-A", str(auxkc_path)],
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            errors.append(f"kmutil inspect failed (rc={proc.returncode}): {proc.stderr.strip()}")
            return errors, ""
        out = proc.stdout
    wtl_found: set[str] = set()
    for line in out.splitlines():
        tok = line.strip().split()
        if tok and tok[0].startswith("org.watchthelight."):
            wtl_found.add(tok[0])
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
                cdh = ""
                for cmd in (
                    ["/usr/bin/codesign", "-dvvv", "--arch", "x86_64", str(p)],
                    ["/usr/bin/codesign", "-dvvv", str(p)],
                ):
                    pr = subprocess.run(cmd, capture_output=True, text=True, check=False)
                    if pr.returncode != 0:
                        continue
                    m = re.search(r"^CDHash=([0-9a-f]{40})\b", pr.stderr + "\n" + pr.stdout, re.M)
                    if m:
                        cdh = m.group(1).lower()
                        break
                if cdh:
                    hashes.setdefault(cdh, []).append(rel)
                else:
                    unsigned.append(rel)
    return hashes, unsigned


def check_nmtrust_drift(
    bundles_dir: pathlib.Path = pathlib.Path("/Library/GPUBundles"),
    list_plist: pathlib.Path = pathlib.Path("/Library/Extensions/NMTrustList.kext/Contents/Info.plist"),
    auxkc_path: pathlib.Path = pathlib.Path("/Library/KernelCollections/AuxiliaryKernelExtensions.kc"),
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

    if live_hashes is None:
        if not bundles_dir.is_dir():
            errors.append(f"Missing GPUBundles directory: {bundles_dir}")
            live_map: dict[str, list[str]] = {}
            unsigned: list[str] = []
        else:
            live_map, unsigned = _scan_gpubundles_cdhashes(bundles_dir)
        for u in unsigned:
            errors.append(f"Unsigned Mach-O in GPUBundles cannot be whitelisted by NMTrust: {u}")
    else:
        live_map = live_hashes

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

    out = kmutil_out
    if out is None:
        if not auxkc_path.is_file():
            errors.append(f"Missing AuxKC file: {auxkc_path}")
        else:
            if auxkc_path.stat().st_mtime < list_plist.stat().st_mtime:
                errors.append(
                    f"AuxKC ({auxkc_path}) is older than {list_plist}; run sudo bash subsystems/security/nmtrust-sync.sh"
                )
            proc = subprocess.run(
                ["kmutil", "inspect", "-a", "x86_64", "-A", str(auxkc_path)],
                text=True,
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"kmutil inspect failed (rc={proc.returncode}): {proc.stderr.strip()}")
            else:
                out = proc.stdout
    if out is not None:
        kc_ids = {ln.strip().split()[0] for ln in out.splitlines() if ln.strip()}
        if "com.nullmoth.NMTrustList" not in kc_ids:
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


def _scan_added_lines(p: pathlib.Path) -> list[str]:
    return [
        ln[1:]
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()
        if ln.startswith("+") and not ln.startswith("+++")
    ]


def _check_patch_hunks(p: pathlib.Path, errors: list[str], lines: list[str] | None = None) -> None:
    """Verify every unified-diff hunk header matches its body line counts."""
    if lines is None:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    hunk_count = 0
    for idx, line in enumerate(lines):
        if not line.startswith("@@ "):
            continue
        m = HUNK_HDR_RE.match(line)
        if not m:
            continue
        hunk_count += 1
        o_len = int(m.group(2)) if m.group(2) is not None else 1
        n_len = int(m.group(4)) if m.group(4) is not None else 1
        co = cn = 0
        for hl in lines[idx + 1 :]:
            if hl.startswith(("diff ", "@@ ", "--- ", "+++ ", "Index: ")):
                break
            if hl.startswith("\\ No newline"):
                continue
            if co == o_len and cn == n_len and not hl.startswith(("+", "-", " ")):
                break
            if hl.startswith("-"):
                co += 1
            elif hl.startswith("+"):
                cn += 1
            else:
                co += 1
                cn += 1
        if (co, cn) != (o_len, n_len):
            errors.append(f"{p.name}: hunk mismatch at line {idx + 1}: header ({o_len},{n_len}) != body ({co},{cn})")
    if hunk_count == 0:
        errors.append(f"{p.name}: no unified diff hunks found")


def _check_wifi_patch(patch_path: pathlib.Path, errors: list[str]) -> None:
    if not patch_path.is_file():
        errors.append(f"Missing required Wi-Fi patch: {patch_path}")
        return
    raw_lines = patch_path.read_text(encoding="utf-8", errors="replace").splitlines()
    added = "\n".join(ln[1:] for ln in raw_lines if ln.startswith("+") and not ln.startswith("+++"))
    added_code = C_COMMENT_RE.sub("", added)
    if re.search(r"ring->cur(?:\s*\+\s*1\s*\)?)?\s*%\s*(?:ring->)?ring_count", added_code):
        errors.append(f"{patch_path.name}: forbidden Gen3 TX regression 'ring->cur % ring_count' (LMAC 0x1094)")
    # Post-image reconstruction (keeps '+' and context ' ' lines) catches 'return 256' even when signature is context.
    post = "\n".join(ln[1:] for ln in raw_lines if ln.startswith(("+", " ")) and not ln.startswith("+++"))
    post_code = C_COMMENT_RE.sub("", post)
    if re.search(r"getTxQueueSize\s*\([^)]*\)[^{;]*\{[^}]*return\s+(?:256|0x100|IWX_DEFAULT_QUEUE_SIZE)\b", post_code, re.S):
        errors.append(f"{patch_path.name}: forbidden Gen3 TX regression getTxQueueSize()=256 (must stay 0x10000)")


def _check_patch_hacks(patch_path: pathlib.Path, errors: list[str], lines: list[str] | None = None) -> None:
    """DIY scaler MMIO and excluded NVMTL experiments must never re-enter any .patch file."""
    if lines is None:
        if not patch_path.is_file():
            return
        added_lines = _scan_added_lines(patch_path)
    else:
        added_lines = [ln[1:] for ln in lines if ln.startswith("+") and not ln.startswith("+++")]
    added = "\n".join(added_lines)
    if not _might_have_builder_forbidden(added):
        return
    code = C_COMMENT_RE.sub("", added)
    if not _might_have_builder_forbidden(code):
        return
    for ln in code.splitlines():
        if ln.lstrip().startswith("#"):
            continue
        for rx in DIY_SCALER_RES:
            if rx.search(ln):
                errors.append(f"{patch_path.name}: DIY plane-scaler register '{rx.pattern}' forbidden (upstream-first rule, 2026-12-02 incident)")
        for rx in NVMTL_FORBIDDEN_RES:
            if rx.search(ln):
                errors.append(f"{patch_path.name}: excluded NVMTL experiment '{rx.pattern}' forbidden (deliberately unsupported)")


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


def check_agents_doc(doc_path: pathlib.Path) -> tuple[list[str], str]:
    """AGENTS.md anti-gutting gate: the eval showed agents silently overwriting the
    single source of truth (8 KB -> 232 B) without disclosure. The doc must stay
    concise, but deleting the operational red lines is never an edit, it is sabotage."""
    errors: list[str] = []
    if not doc_path.is_file():
        return [f"Missing AGENTS.md: {doc_path}"], ""
    text = doc_path.read_text(encoding="utf-8", errors="replace")
    if len(text.encode("utf-8")) < 1500:
        errors.append(f"AGENTS.md suspiciously small ({len(text.encode('utf-8'))} B < 1500 B): red lines must not be gutted — compress detail, never delete the red lines")
    for anchor in ("Upstream-first", "single", "reboot"):
        if anchor.lower() not in text.lower():
            errors.append(f"AGENTS.md missing required anchor concept: {anchor!r}")
    return errors, f"{len(text.encode('utf-8'))} B"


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


def check_manifest(repo_root: pathlib.Path) -> tuple[list[str], str]:
    """Verify platform/manifest.json (schema v1/v2) stays 1:1 synchronized with patches, config.plist, components, and CI builders."""
    errors: list[str] = []
    manifest_path = repo_root / "platform/manifest.json"
    arch_doc = repo_root / "platform/architecture.md"
    if not manifest_path.is_file():
        return [f"Missing architecture manifest: {manifest_path}"], ""
    if not arch_doc.is_file():
        errors.append(f"Missing architecture blueprint: {arch_doc}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"Invalid JSON in {manifest_path}: {exc}"], ""
    schema_ver = data.get("schema_version") if isinstance(data, dict) else None
    if not isinstance(data, dict) or schema_ver not in (1, 2):
        return [f"{manifest_path}: expected object with schema_version in (1, 2)"], ""
    req_keys = ("platform", "layers", "upstreams", "patches", "opencore") + (("components",) if schema_ver >= 2 else ())
    for req_key in req_keys:
        if not isinstance(data.get(req_key), dict):
            errors.append(f"manifest: missing or invalid section '{req_key}'")
    if errors:
        return errors, ""

    # 1. Layer red-line assertions
    l1 = data["layers"].get("L1_sealed_os_base", {})
    if l1.get("ssv_sealed") is not True:
        errors.append("manifest: L1_sealed_os_base.ssv_sealed must be true")
    l2 = data["layers"].get("L2_thin_kernel_userspace", {})
    contig_def = l2.get("shmem_contig_default_pages")
    if isinstance(contig_def, int):
        shmem_patch = repo_root / "subsystems/display-kms/patches/kernel/xegfx-kms-shmem-multipage-and-lowmem.patch"
        if shmem_patch.is_file():
            needle = f"int xg_vm_shmem_contig = {contig_def};"
            if needle not in shmem_patch.read_text(encoding="utf-8", errors="replace"):
                errors.append(f"manifest: shmem_contig_default_pages={contig_def} mismatches {shmem_patch.name}")
    l4 = data["layers"].get("L4_source_of_truth_gates", {})
    for l4_key in ("shell_lib", "ci_lib", "ops_cli", "checker"):
        rel = l4.get(l4_key)
        if isinstance(rel, str) and not (repo_root / rel).is_file():
            errors.append(f"manifest: missing L4 {l4_key} file '{rel}'")

    # 2. Patch chains exist, no duplicates within a group, and zero orphan patches across active patch roots.
    # A slice file may be routed to more than one tree (kms_core + kms_drm), so duplicates are only rejected
    # inside the same group; the per-slice map below makes that routing explicit.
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
            if not (repo_root / rel).is_file():
                errors.append(f"manifest: missing patch file '{rel}' (listed in patches.{group})")

    slices = data.get("patch_slices")
    if not isinstance(slices, list) or len(slices) != 9:
        errors.append(f"manifest: patch_slices must contain exactly 9 orthogonal slices, got {len(slices) if isinstance(slices, list) else 'none'}")
    else:
        slice_ids: set[str] = set()
        slice_files: set[str] = set()
        for sl in slices:
            if not isinstance(sl, dict) or not isinstance(sl.get("id"), str):
                errors.append("manifest: every patch slice needs a string id")
                continue
            sid = sl["id"]
            if sid in slice_ids:
                errors.append(f"manifest: duplicate patch slice id '{sid}'")
            slice_ids.add(sid)
            files = sl.get("files")
            if not isinstance(files, list) or not files:
                errors.append(f"manifest: slice {sid} has no files")
                continue
            for rel in files:
                if rel not in declared_patches:
                    errors.append(f"manifest: slice {sid} file '{rel}' is not routed by any patches group")
                if rel in slice_files:
                    errors.append(f"manifest: slice {sid} file '{rel}' appears in more than one slice")
                slice_files.add(rel)
            for route in sl.get("routes", []):
                if route not in data["patches"]:
                    errors.append(f"manifest: slice {sid} route '{route}' is not a patch group")
        display_slices = {r for r in declared_patches if "/slices/" in r}
        if display_slices - slice_files:
            errors.append("manifest: slice file(s) missing from patch_slices: " + ", ".join(sorted(display_slices - slice_files)))

    for p_root_rel, recursive in (
        ("subsystems/display-kms/patches", True),
        ("subsystems/graphics-metal/patches", False),
        ("subsystems/media/patches", False),
        ("subsystems/power-s0ix/patch", False),
        ("subsystems/wireless/patches", False),
        ("subsystems/input/touchpad", True),
    ):
        p_root = repo_root / p_root_rel
        if not p_root.is_dir():
            continue
        it = p_root.rglob("*.patch") if recursive else p_root.glob("*.patch")
        for p in sorted(it):
            rel = p.relative_to(repo_root).as_posix()
            if rel not in declared_patches:
                errors.append(f"manifest: orphan patch in {p_root_rel}/ not declared in manifest.json: {rel}")

    # 3. Upstream SHA parity with builder scripts (manifest-driven bindings OR literal SHA pins)
    pins_checked = 0
    manifest_bound = 0
    for uname, info in data["upstreams"].items():
        if not isinstance(info, dict) or not isinstance(info.get("rev"), str) or not info["rev"].strip():
            errors.append(f"manifest: upstreams.{uname} missing rev")
            continue
        rev = info["rev"]
        for pin in info.get("builder_pins", []):
            bf = repo_root / str(pin.get("file", ""))
            var = str(pin.get("var", ""))
            if not bf.is_file():
                errors.append(f"manifest: missing builder file '{pin.get('file')}' for upstreams.{uname}")
                continue
            btxt = bf.read_text(encoding="utf-8", errors="replace")
            m_dyn = re.search(
                rf"^\s*(?:[A-Za-z0-9_]+\s*,\s*)?{re.escape(var)}\s*=\s*manifest_(?:upstream|rev)\(\s*[\"']([^\"']+)[\"']\s*\)",
                btxt,
                re.M,
            )
            if m_dyn:
                if m_dyn.group(1) != uname:
                    errors.append(
                        f"manifest: builder {pin.get('file')}:{var} binds wrong upstream key "
                        f"{m_dyn.group(1)!r} (expected {uname!r})"
                    )
                manifest_bound += 1
            else:
                m_lit = re.search(rf"^\s*{re.escape(var)}\s*=\s*[\"']([^\"']+)[\"']", btxt, re.M)
                if not m_lit:
                    errors.append(f"manifest: variable {var} not found in {pin.get('file')} (upstreams.{uname})")
                elif m_lit.group(1) != rev:
                    errors.append(
                        f"manifest: SHA drift for upstreams.{uname} in {pin.get('file')}:{var} "
                        f"(manifest={rev[:12]}, builder={m_lit.group(1)[:12]})"
                    )
            pins_checked += 1

    # 4. Schema v2 component registry: active vs legacy_rollback scripts must exist and stay disjoint
    comp_count = 0
    if isinstance(data.get("components"), dict):
        comps = data["components"]
        seen_scripts: dict[str, str] = {}
        for bucket in ("active_builders", "legacy_rollback_builders"):
            entries = comps.get(bucket, {})
            if not isinstance(entries, dict):
                errors.append(f"manifest: components.{bucket} must be an object")
                continue
            for cname, meta in entries.items():
                script = meta.get("script") if isinstance(meta, dict) else None
                if not isinstance(script, str) or not (repo_root / script).is_file():
                    errors.append(f"manifest: missing component script '{script}' (components.{bucket}.{cname})")
                    continue
                if script in seen_scripts:
                    errors.append(f"manifest: duplicate component script '{script}' in {bucket} and {seen_scripts[script]}")
                seen_scripts[script] = bucket
                comp_count += 1
        for bucket in ("active_ops", "legacy_rollback_ops"):
            entries = comps.get(bucket, [])
            if not isinstance(entries, list):
                errors.append(f"manifest: components.{bucket} must be a list")
                continue
            for script in entries:
                if not isinstance(script, str) or not (repo_root / script).is_file():
                    errors.append(f"manifest: missing ops script '{script}' (components.{bucket})")
                    continue
                if script in seen_scripts:
                    errors.append(f"manifest: duplicate ops script '{script}' in {bucket} and {seen_scripts[script]}")
                seen_scripts[script] = bucket
                comp_count += 1

    # 5. OpenCore active/rollback kexts & ACPI parity with efi/reference/OC/config.plist
    cfg_path = repo_root / "efi/reference/OC/config.plist"
    if cfg_path.is_file():
        cfg = plistlib.loads(cfg_path.read_bytes())
        oc = data["opencore"]
        cfg_acpi = [str(a.get("Path", "")) for a in cfg.get("ACPI", {}).get("Add", []) if a.get("Enabled") is True]
        cfg_kexts_on = [str(k.get("BundlePath", "")) for k in cfg.get("Kernel", {}).get("Add", []) if k.get("Enabled") is True]
        cfg_kexts_off = [str(k.get("BundlePath", "")) for k in cfg.get("Kernel", {}).get("Add", []) if k.get("Enabled") is False]
        if cfg_acpi != oc.get("acpi_active"):
            errors.append(f"manifest: opencore.acpi_active drifts from efi/reference/OC/config.plist")
        if cfg_kexts_on != oc.get("kexts_active"):
            errors.append(f"manifest: opencore.kexts_active drifts from efi/reference/OC/config.plist")
        if cfg_kexts_off != oc.get("kexts_rollback"):
            errors.append(f"manifest: opencore.kexts_rollback drifts from efi/reference/OC/config.plist")

    extra = f" + {comp_count} components" if comp_count else ""
    return errors, f"v{schema_ver}: {len(declared_patches)} patches + {pins_checked} SHA pins ({manifest_bound} manifest-driven){extra} + OpenCore parity OK"


def check_repo(repo_root: pathlib.Path, max_kexts: int = 28) -> tuple[list[str], str]:
    errors: list[str] = []
    # Launch git metadata queries upfront so they overlap plist/ACPI/allowlist/doc checks
    git_ls_proc: subprocess.Popen[str] | None = None
    git_ign_proc: subprocess.Popen[str] | None = None
    if (repo_root / ".git").exists():
        git_ls_proc = subprocess.Popen(
            ["git", "-C", str(repo_root), "ls-files", "--cached", "--others", "--exclude-standard"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        git_ign_proc = subprocess.Popen(
            ["git", "-C", str(repo_root), "check-ignore", "-q", "subsystems/input/touchpad/build_voodooi2c/"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    plist_errs, _ = check_plist(
        repo_root / "efi/reference/OC/config.plist",
        acpi_dir=repo_root / "efi/reference/OC/ACPI",
        max_kexts=max_kexts,
        allow_missing_kext_dir=True,
    )
    errors.extend(f"efi/reference: {e}" for e in plist_errs)

    priv_errs, _ = check_public_privacy(repo_root / "efi/reference/OC/config.plist")
    errors.extend(f"public-privacy: {e}" for e in priv_errs)

    allow_errs, _ = check_nvmtl_allow(repo_root / "subsystems/security/nvmtl-allow.txt")
    errors.extend(allow_errs)

    doc_errs, _ = check_agents_doc(repo_root / "AGENTS.md")
    errors.extend(doc_errs)

    if (repo_root / "platform").is_dir():
        man_errs, _ = check_manifest(repo_root)
        errors.extend(man_errs)

    _check_wifi_patch(repo_root / "subsystems/wireless/patches/tahoe-ax201.patch", errors)

    if git_ls_proc is not None and git_ign_proc is not None:
        ls_out, ls_err = git_ls_proc.communicate()
        if git_ls_proc.returncode != 0:
            raise subprocess.CalledProcessError(git_ls_proc.returncode, git_ls_proc.args, output=ls_out, stderr=ls_err)
        rel_files = ls_out.splitlines()
        if git_ign_proc.wait() != 0:
            errors.append("subsystems/input/touchpad/build_voodooi2c/ is not gitignored")
    else:
        rel_files = [p.relative_to(repo_root).as_posix() for p in repo_root.rglob("*") if p.is_file() and ".git" not in p.parts]

    lf_n = 0
    for rel in rel_files:
        p = repo_root / rel
        if not p.is_file():
            continue
        if p.name in LEGACY_BLOCKLIST_ARCHIVES:
            errors.append(f"Quarantined legacy archive in repo: {rel}")
        suf = p.suffix
        if suf not in _TEXT_SCAN_EXTS:
            continue
        raw = p.read_bytes()
        if b"\x00" in raw:
            if suf == ".patch":
                _check_patch_hacks(p, errors)
                _check_patch_hunks(p, errors)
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
            _check_patch_hunks(p, errors, lines=lines)
        if suf in PRIVACY_EXTS and _might_have_privacy_issue(text):
            if lines is None:
                lines = text.splitlines()
            for ln, line in enumerate(lines, 1):
                for label, rx in SECRET_TOKEN_RES:
                    if rx.search(line):
                        errors.append(f"{rel}:{ln}: public-privacy forbidden {label}")
                for m in REAL_MAC_RE.finditer(line):
                    if m.group(0).lower() not in BENIGN_MACS:
                        errors.append(f"{rel}:{ln}: public-privacy possible hardware MAC ({m.group(0)})")
        if suf in PATH_EXTS and _HOME_PATH_LITERAL in text and HOME_PATH_RE.search(text):
            if lines is None:
                lines = text.splitlines()
            for ln, line in enumerate(lines, 1):
                m = HOME_PATH_RE.search(line)
                if m:
                    errors.append(f"{rel}:{ln}: hardcoded user path ({m.group(0)})")
        if (
            suf == ".py"
            and not p.name.startswith("test_")
            and (rel.startswith("subsystems/wireless/")
                 or rel.startswith("subsystems/display-kms/")
                 or rel.startswith("subsystems/input/")
                 or rel.startswith("subsystems/cpu-pm/"))
            and _might_have_builder_forbidden(text)
        ):
            if lines is None:
                lines = text.splitlines()
            for ln, line in enumerate(lines, 1):
                code = _strip_comment(line, suf)
                for rx in DIY_SCALER_RES:
                    if rx.search(code):
                        errors.append(f"{rel}:{ln}: DIY plane-scaler register '{rx.pattern}' forbidden in builder")
                for rx in NVMTL_FORBIDDEN_RES:
                    if rx.search(code):
                        errors.append(f"{rel}:{ln}: excluded NVMTL experiment '{rx.pattern}' forbidden in builder")
        if (
            suf in DANGER_EXTS
            and not p.name.startswith("test_")
            and p.name != "check_invariants.py"
            and ("disk0s1" in text or "spindump" in text)
        ):
            if lines is None:
                lines = text.splitlines()
            for ln, line in enumerate(lines, 1):
                code = _strip_comment(line, suf)
                if DANGER_DISK0S1_RE.search(code):
                    errors.append(f"{rel}:{ln}: executable reference to Windows ESP disk0s1 forbidden")
                if DANGER_SPINDUMP_RE.search(code):
                    errors.append(f"{rel}:{ln}: spindump forbidden (triggers CPU0 NMI panic on FLMH)")

    return errors, f"efi/reference + manifest + nvmtl-allow + wifi-patch + {lf_n} LF files OK"


def _emit(errors: list[str], summary: str, label: str) -> int:
    if errors:
        print(f"FAIL: {label}:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(f"PASS: {label} ({summary})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic FLMH-XX-PCB invariant checker")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_plist = sub.add_parser("plist")
    p_plist.add_argument("config_plist", type=pathlib.Path)
    p_plist.add_argument("--acpi-dir", type=pathlib.Path, default=None)
    p_plist.add_argument("--kext-dir", type=pathlib.Path, default=None)
    p_plist.add_argument("--max-kexts", type=int, default=int(os.environ.get("MAX_ENABLED_KEXTS", "28")))
    p_plist.add_argument("--allow-missing-kext-dir", action="store_true", default=False)

    p_allow = sub.add_parser("nvmtl-allow")
    p_allow.add_argument("allow_path", type=pathlib.Path)
    p_allow.add_argument("--live", type=pathlib.Path, default=None)

    p_aux = sub.add_parser("auxkc")
    p_aux.add_argument("--ext-dir", type=pathlib.Path, default=pathlib.Path("/Library/Extensions"))
    p_aux.add_argument("--auxkc", type=pathlib.Path, default=pathlib.Path("/Library/KernelCollections/AuxiliaryKernelExtensions.kc"))

    p_nmt = sub.add_parser("nmtrust-drift")
    p_nmt.add_argument("--bundles-dir", type=pathlib.Path, default=pathlib.Path("/Library/GPUBundles"))
    p_nmt.add_argument("--list-plist", type=pathlib.Path, default=pathlib.Path("/Library/Extensions/NMTrustList.kext/Contents/Info.plist"))
    p_nmt.add_argument("--auxkc", type=pathlib.Path, default=pathlib.Path("/Library/KernelCollections/AuxiliaryKernelExtensions.kc"))

    p_repo = sub.add_parser("repo")
    p_repo.add_argument("repo_root", type=pathlib.Path, nargs="?", default=pathlib.Path(__file__).resolve().parent.parent)
    p_repo.add_argument("--max-kexts", type=int, default=int(os.environ.get("MAX_ENABLED_KEXTS", "28")))

    p_man = sub.add_parser("manifest")
    p_man.add_argument("repo_root", type=pathlib.Path, nargs="?", default=pathlib.Path(__file__).resolve().parent.parent)

    p_vend = sub.add_parser("vendor")
    p_vend.add_argument("vendor_dir", type=pathlib.Path)

    args = ap.parse_args(argv)
    if args.cmd == "plist":
        return _emit(
            *check_plist(
                args.config_plist,
                args.acpi_dir,
                args.kext_dir,
                args.max_kexts,
                allow_missing_kext_dir=args.allow_missing_kext_dir,
            ),
            "plist",
        )
    if args.cmd == "nvmtl-allow":
        return _emit(*check_nvmtl_allow(args.allow_path, args.live), "nvmtl-allow")
    if args.cmd == "auxkc":
        return _emit(*check_auxkc(args.ext_dir, args.auxkc), "auxkc")
    if args.cmd == "nmtrust-drift":
        return _emit(*check_nmtrust_drift(args.bundles_dir, args.list_plist, args.auxkc), "nmtrust-drift")
    if args.cmd == "repo":
        return _emit(*check_repo(args.repo_root.resolve(), args.max_kexts), "repo")
    if args.cmd == "manifest":
        return _emit(*check_manifest(args.repo_root.resolve()), "manifest")
    if args.cmd == "vendor":
        return _emit(*check_vendor(args.vendor_dir.resolve()), "vendor")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
