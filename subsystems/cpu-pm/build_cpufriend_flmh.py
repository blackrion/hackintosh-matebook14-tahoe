#!/usr/bin/env python3
"""Deterministic CPU power payloads for FLMH-XX-PCB (MacBookPro16,1):

  1. CPUFriendDataProvider.kext — tag-checked LFM / CPUFloor / perf-bias / EPP /
     io_epp_boost tuning across all FrequencyVectors, verified byte-exact outside
     target offsets, written as a codeless kext validated by plutil.
  2. APIC-FLMH-BSP0.aml — canonical 16T MADT with the 2 cacheless SoC LP-E island
     cores (APIC IDs 64, 66) disabled and AP slots sorted strictly ascending so
     XNU cpu_topology ordering cannot fire ml_cpu_init_completed() early
     (osfmk/i386/cpu_topology.c:121 & machine_routines.c:661).
"""

from __future__ import annotations

import argparse
import pathlib
import plistlib
import struct
import subprocess
import sys

STOCK_MBP161_PLIST = pathlib.Path(
    "/System/Library/Extensions/IOPlatformPluginFamily.kext/Contents/PlugIns/"
    "X86PlatformPlugin.kext/Contents/Resources/Mac-E1008331FDC96864.plist"
)

FV_TABLE_START = 0x1BB4
FV_TABLE_STRIDE = 0x24
FV_NAME_LEN = 20
FV_LFM_OFFSET = 0x04

LPE_APIC_IDS = {64, 66}
# Slot 0 is pinned to BSP (APIC 32); APs [1..15] sorted ascending by lapic_id.
CANONICAL_APIC_ORDER = [32, 0, 2, 4, 6, 8, 10, 12, 14, 16, 17, 24, 25, 33, 40, 41]


def load_power_plist(src: pathlib.Path) -> dict:
    if src.is_dir():
        src = src / "Contents/Info.plist"
    data = plistlib.loads(src.read_bytes())
    if "IOPlatformPowerProfile" in data:
        return data
    cf = (
        data.get("IOKitPersonalities", {})
        .get("CPUFriendDataProvider", {})
        .get("cf-frequency-data")
    )
    if not isinstance(cf, (bytes, bytearray)):
        raise ValueError(f"{src}: missing IOPlatformPowerProfile and cf-frequency-data")
    return plistlib.loads(cf)


def find_table_entry(fv: bytes, tag: bytes) -> int:
    pos = FV_TABLE_START
    while pos + FV_TABLE_STRIDE <= len(fv):
        name = fv[pos : pos + FV_NAME_LEN].split(b"\x00", 1)[0]
        if not name:
            break
        if name == tag:
            return pos + FV_NAME_LEN
        pos += FV_TABLE_STRIDE
    raise ValueError(f"FrequencyVector missing required parameter tag {tag!r}")


def patch_frequency_vector(
    fv: bytes,
    lfm: int,
    epp: int,
    perf_bias: int,
    io_epp_boost: int,
) -> tuple[bytes, dict[str, tuple[int, int]]]:
    if len(fv) < FV_TABLE_START + FV_TABLE_STRIDE:
        raise ValueError(f"Unexpected FrequencyVector length {len(fv)}")
    ver = struct.unpack_from("<I", fv, 0)[0]
    if ver != 2:
        raise ValueError(f"Unexpected FrequencyVector version {ver} (expected 2)")

    buf = bytearray(fv)
    changes: dict[str, tuple[int, int]] = {}

    old_lfm = struct.unpack_from("<I", buf, FV_LFM_OFFSET)[0]
    struct.pack_into("<I", buf, FV_LFM_OFFSET, lfm)
    changes["lfm"] = (old_lfm, lfm)

    allowed_offsets = set(range(FV_LFM_OFFSET, FV_LFM_OFFSET + 4))
    for tag, new_val in (
        (b"perf-bias", perf_bias),
        (b"epp", epp),
        (b"io_epp_boost", io_epp_boost),
    ):
        val_off = find_table_entry(fv, tag)
        old_val = struct.unpack_from("<I", buf, val_off)[0]
        struct.pack_into("<I", buf, val_off, new_val)
        changes[tag.decode("ascii")] = (old_val, new_val)
        allowed_offsets.update(range(val_off, val_off + 4))

    for i in range(len(fv)):
        if buf[i] != fv[i] and i not in allowed_offsets:
            raise AssertionError(f"Unexpected byte mutation at offset 0x{i:04x}")

    return bytes(buf), changes


def build_kext(
    src: pathlib.Path,
    out_kext: pathlib.Path,
    *,
    lfm: int = 0x06,
    epp: int = 0x80,
    perf_bias: int = 0x05,
    io_epp_boost: int = 0x60,
    cpu_floor: int | None = None,
) -> dict:
    for name, val, lo, hi in (
        ("lfm", lfm, 0x04, 0x10),
        ("epp", epp, 0x00, 0xFF),
        ("perf_bias", perf_bias, 0x00, 0x0F),
        ("io_epp_boost", io_epp_boost, 0x00, 0xFF),
    ):
        if not (lo <= val <= hi):
            raise ValueError(f"{name}={val} out of safe range [{lo}, {hi}]")

    inner = load_power_plist(src)
    prof = inner["IOPlatformPowerProfile"]
    fvs = prof.get("FrequencyVectors")
    if not isinstance(fvs, list) or not fvs:
        raise ValueError("Missing FrequencyVectors list")

    patched_fvs = []
    fv_summary = []
    for fv in fvs:
        pfv, ch = patch_frequency_vector(fv, lfm, epp, perf_bias, io_epp_boost)
        patched_fvs.append(pfv)
        fv_summary.append(ch)
    prof["FrequencyVectors"] = patched_fvs

    old_floor = prof.get("CPUFloor")
    new_floor = cpu_floor if cpu_floor is not None else lfm * 100
    if not (400 <= new_floor <= 2000):
        raise ValueError(f"cpu_floor={new_floor} out of safe range [400, 2000]")
    if old_floor is not None:
        prof["CPUFloor"] = new_floor

    cf_bytes = plistlib.dumps(inner, fmt=plistlib.FMT_XML, sort_keys=True)
    info_plist = {
        "CFBundleIdentifier": "org.acidanthera.driver.CPUFriendDataProvider",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "CPUFriendDataProvider",
        "CFBundlePackageType": "KEXT",
        "CFBundleShortVersionString": "1.0.1",
        "CFBundleVersion": "1.0.1",
        "IOKitPersonalities": {
            "CPUFriendDataProvider": {
                "CFBundleIdentifier": "com.apple.driver.AppleACPIPlatform",
                "IOClass": "AppleACPICPU",
                "IONameMatch": "processor",
                "IOProbeScore": 1100,
                "IOProviderClass": "IOACPIPlatformDevice",
                "cf-frequency-data": cf_bytes,
            }
        },
        "NSHumanReadableCopyright": "Copyright © 2017-2025 PMheart. All rights reserved.",
        "OSBundleRequired": "Root",
    }

    plist_path = out_kext / "Contents/Info.plist"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = plist_path.with_suffix(".plist.tmp")
    tmp_path.write_bytes(plistlib.dumps(info_plist, fmt=plistlib.FMT_XML, sort_keys=True))
    try:
        subprocess.run(["plutil", "-lint", str(tmp_path)], check=True, stdout=subprocess.DEVNULL)
        tmp_path.replace(plist_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "out": str(out_kext),
        "fv_count": len(patched_fvs),
        "cpu_floor": (old_floor, new_floor),
        "changes": fv_summary[0],
    }


def patch_apic_disable_lpe(apic_in: pathlib.Path, apic_out: pathlib.Path) -> dict:
    """Rebuild APIC-FLMH-BSP0.aml from the OEM x2APIC MADT dump.

    Converts the 48 Type 9 (x2APIC, 16-byte) records into legacy Type 0 (LAPIC,
    8-byte) records ordered canonically for XNU: slot 0 pinned to BSP (APIC 32),
    AP slots [1..15] filled strictly ascending by apic_id, remaining slots padded
    disabled. The 2 cacheless SoC LP-E island cores (APIC 64, 66) are dropped.
    Trailing IOAPIC/ISO records are preserved verbatim; the OEM x2APIC NMI block
    is normalized to a classic LAPIC NMI record matching the golden baseline.
    """
    data = bytearray(apic_in.read_bytes())
    if len(data) < 44 or data[:4] != b"APIC":
        raise ValueError(f"Invalid MADT header (len={len(data)}, sig={data[:4]!r})")
    table_len = int.from_bytes(data[4:8], "little")
    if table_len != len(data):
        raise ValueError(f"Length mismatch: header {table_len} != file {len(data)}")

    # Parse MADT TLV records: collect Type 9 x2APIC IDs and preserve all non-Type-9/10 records
    off = 44
    x2_ids = []
    other_recs = bytearray()
    saw_x2nmi = False
    while off < len(data):
        if off + 2 > len(data):
            raise ValueError(f"Truncated MADT trailing byte at {off}")
        etype, elen = data[off], data[off + 1]
        if elen < 2 or off + elen > len(data):
            raise ValueError(f"Malformed MADT record at {off} (type={etype}, len={elen})")
        rec = bytes(data[off : off + elen])
        if etype == 9 and elen == 16:
            xid, flags = struct.unpack_from("<II", data, off + 4)
            if flags & 1 and xid != 0xFFFFFFFF:
                x2_ids.append(xid)
        elif etype == 10:
            saw_x2nmi = True
        else:
            other_recs += rec
        off += elen

    if len(x2_ids) != 18:
        raise ValueError(f"Expected 18 enabled OEM x2APIC threads (16T + 2 LP-E), got {len(x2_ids)}: {sorted(x2_ids)}")
    if 32 not in x2_ids or not (LPE_APIC_IDS <= set(x2_ids)):
        raise ValueError(f"Expected BSP 32 and LP-E {sorted(LPE_APIC_IDS)} in OEM dump: {sorted(x2_ids)}")
    if not saw_x2nmi:
        raise ValueError("x2APIC NMI record (type 10) not found in MADT")

    kept = sorted(a for a in x2_ids if a not in LPE_APIC_IDS)
    canonical = [32] + [a for a in kept if a != 32]
    if canonical != CANONICAL_APIC_ORDER:
        raise ValueError(f"Unexpected canonical 16T APIC order: {canonical}")

    recs = bytearray()
    for slot in range(48):
        if slot < len(canonical):
            recs += bytes([0, 8, slot, canonical[slot], 1, 0, 0, 0])
        else:
            recs += bytes([0, 8, slot, 0xFF, 0, 0, 0, 0])

    nmi = bytes([4, 6, 0xFF, 0x0D, 0x00, 0x01])
    out = bytearray(data[:44]) + recs + other_recs + nmi
    out[4:8] = len(out).to_bytes(4, "little")
    out[9] = 0
    out[9] = (-sum(out)) & 0xFF
    apic_out.write_bytes(bytes(out))
    return {
        "apic_out": str(apic_out),
        "size": len(out),
        "checksum": f"0x{out[9]:02x}",
        "enabled_threads": len(canonical),
        "canonical_apic_order": canonical,
        "disabled_lpe_apic_ids": sorted(LPE_APIC_IDS),
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Build tuned CPUFriendDataProvider.kext / canonical APIC table for FLMH-XX-PCB")
    ap.add_argument("--source", type=pathlib.Path, default=STOCK_MBP161_PLIST,
                    help="Source Mac-E1008331FDC96864.plist or existing CPUFriendDataProvider.kext")
    ap.add_argument("--out", type=pathlib.Path, default=None,
                    help="Output CPUFriendDataProvider.kext directory path")
    ap.add_argument("--apic-in", type=pathlib.Path, default=None,
                    help="OEM MADT dump (e.g. subsystems/acpi/artifacts/dump/APIC.aml)")
    ap.add_argument("--apic-out", type=pathlib.Path, default=None,
                    help="Output APIC-FLMH-BSP0.aml path")
    ap.add_argument("--lfm", type=lambda s: int(s, 0), default=0x06)
    ap.add_argument("--epp", type=lambda s: int(s, 0), default=0x80)
    ap.add_argument("--perf-bias", type=lambda s: int(s, 0), default=0x05)
    ap.add_argument("--io-epp-boost", type=lambda s: int(s, 0), default=0x60)
    args = ap.parse_args(argv)

    if not args.out and not (args.apic_in and args.apic_out):
        ap.error("Specify --out and/or both --apic-in and --apic-out.")
    if bool(args.apic_in) != bool(args.apic_out):
        ap.error("--apic-in and --apic-out must be provided together.")

    if args.out:
        res = build_kext(
            args.source,
            args.out,
            lfm=args.lfm,
            epp=args.epp,
            perf_bias=args.perf_bias,
            io_epp_boost=args.io_epp_boost,
        )
        ch = res["changes"]
        print(
            f"BUILT_OK out={res['out']} fvs={res['fv_count']} "
            f"CPUFloor={res['cpu_floor'][0]}->{res['cpu_floor'][1]} "
            f"LFM=0x{ch['lfm'][0]:02x}->0x{ch['lfm'][1]:02x} "
            f"EPP=0x{ch['epp'][0]:02x}->0x{ch['epp'][1]:02x} "
            f"EPB={ch['perf-bias'][0]}->{ch['perf-bias'][1]} "
            f"io_epp_boost=0x{ch['io_epp_boost'][0]:02x}->0x{ch['io_epp_boost'][1]:02x}"
        )
    if args.apic_in:
        res = patch_apic_disable_lpe(args.apic_in, args.apic_out)
        print(
            f"APIC_OK out={res['apic_out']} size={res['size']} checksum={res['checksum']} "
            f"threads={res['enabled_threads']} order={res['canonical_apic_order']} "
            f"lpe_off={res['disabled_lpe_apic_ids']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
