#!/usr/bin/env python3
"""Native Type 9 x2APIC MADT rewriter for the FLMH-XX-PCB CPU 0/1 NMI investigation.

The factory APIC table describes every logical processor as an x2APIC (Type 9) record.  This tool preserves
those records, removes only the cacheless LP-E cores (APIC ID 64 and 66 by default), sorts the processor
records by APIC ID and recomputes the ACPI checksum.  It never converts Type 9 to the legacy Type 0 form.

  python3 subsystems/acpi/x2apic_madt.py inspect --input APIC.aml
  python3 subsystems/acpi/x2apic_madt.py rewrite --input APIC.aml --output APIC-x2APIC-NMI.aml
  python3 subsystems/acpi/x2apic_madt.py validate --input APIC-x2APIC-NMI.aml
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import struct
import sys
import tempfile

HEADER = 36
MADT_FIXED = 8
ENTRY_OFF = HEADER + MADT_FIXED
TYPE_LOCAL_APIC = 0
TYPE_X2APIC = 9
# SSDT-PLUG-ALT CP00..CP15 order: BSP APIC 32 must stay ACPI Processor UID 0.
BSP_UID_ORDER = (32, 0, 2, 4, 6, 8, 10, 12, 14, 16, 17, 24, 25, 33, 40, 41)


class MadtError(RuntimeError):
    pass


def _checksum(data: bytes | bytearray) -> int:
    return sum(data) & 0xFF


def parse_madt(data: bytes) -> dict:
    if len(data) < ENTRY_OFF:
        raise MadtError("MADT is shorter than its 44-byte header")
    if data[:4] != b"APIC":
        raise MadtError("not an APIC table (missing APIC signature)")
    length = struct.unpack_from("<I", data, 4)[0]
    if length != len(data):
        raise MadtError(f"header length {length} != file size {len(data)}")
    if _checksum(data) != 0:
        raise MadtError("input ACPI checksum is invalid")
    entries = []
    off = ENTRY_OFF
    while off < len(data):
        if off + 2 > len(data):
            raise MadtError(f"truncated MADT entry at {off}")
        etype, elen = data[off], data[off + 1]
        if elen < 2 or off + elen > len(data):
            raise MadtError(f"invalid MADT entry type={etype} length={elen} at {off}")
        raw = data[off:off + elen]
        entry = {"type": etype, "length": elen, "offset": off, "raw": raw}
        if etype == TYPE_LOCAL_APIC:
            if elen != 8:
                raise MadtError(f"Type 0 entry length {elen} != 8 at {off}")
            entry.update({"apic_id": raw[3], "acpi_uid": raw[2], "kind": "local-apic"})
        elif etype == TYPE_X2APIC:
            if elen != 16:
                raise MadtError(f"Type 9 entry length {elen} != 16 at {off}")
            entry.update({"apic_id": struct.unpack_from("<I", raw, 4)[0],
                          "acpi_uid": struct.unpack_from("<I", raw, 12)[0], "kind": "x2apic"})
        else:
            entry["kind"] = "other"
        entries.append(entry)
        off += elen
    seen = set()
    for e in entries:
        if e["type"] not in (TYPE_LOCAL_APIC, TYPE_X2APIC):
            continue
        apic = e["apic_id"]
        if apic == 0xFFFFFFFF:
            continue   # disabled placeholder records repeat by design
        if apic in seen:
            raise MadtError(f"duplicate processor APIC ID {apic}")
        seen.add(apic)
    return {"length": length, "oem_id": data[10:16].decode("ascii", "replace"),
            "oem_table_id": data[16:24].decode("ascii", "replace"),
            "entries": entries,
            "x2apic": sum(1 for e in entries if e["type"] == TYPE_X2APIC),
            "local_apic": sum(1 for e in entries if e["type"] == TYPE_LOCAL_APIC)}


def rewrite(data: bytes, drop: tuple[int, ...] = (64, 66), sort: bool = True) -> bytes:
    parsed = parse_madt(data)
    processors, others = [], []
    uid_by_apic = {apic: uid for uid, apic in enumerate(BSP_UID_ORDER)}
    for e in parsed["entries"]:
        if e["type"] in (TYPE_LOCAL_APIC, TYPE_X2APIC):
            if e.get("apic_id") in drop:
                continue
            raw = bytearray(e["raw"])
            apic = e.get("apic_id")
            if apic in uid_by_apic:
                if e["type"] == TYPE_LOCAL_APIC:
                    raw[2] = uid_by_apic[apic] & 0xFF
                else:
                    struct.pack_into("<I", raw, 12, uid_by_apic[apic])
            processors.append({**e, "raw": bytes(raw), "acpi_uid": uid_by_apic.get(apic, e.get("acpi_uid"))})
        else:
            others.append(e)
    if sort:
        processors.sort(key=lambda e: (e.get("apic_id", 0), e.get("acpi_uid", 0)))
    out = bytearray(data[:ENTRY_OFF])
    for e in processors + others:
        out.extend(e["raw"])
    struct.pack_into("<I", out, 4, len(out))
    out[9] = 0
    out[9] = (-_checksum(out)) & 0xFF
    return bytes(out)


def validate(data: bytes, drop: tuple[int, ...] = (64, 66), require_type9: bool = True,
             require_sorted: bool = True) -> dict:
    parsed = parse_madt(data)
    if require_type9 and parsed["x2apic"] == 0:
        raise MadtError("MADT has no native Type 9 x2APIC record")
    ids = [e["apic_id"] for e in parsed["entries"] if e["type"] in (TYPE_LOCAL_APIC, TYPE_X2APIC)]
    bad = sorted(set(ids) & set(drop))
    if bad:
        raise MadtError("dropped LP-E APIC ID(s) still present: " + ", ".join(map(str, bad)))
    if require_sorted and ids != sorted(ids):
        raise MadtError("processor APIC IDs are not in ascending order")
    by_apic = {e["apic_id"]: e for e in parsed["entries"] if e["type"] in (TYPE_LOCAL_APIC, TYPE_X2APIC)
               and e["apic_id"] != 0xFFFFFFFF}
    if 32 in by_apic and by_apic[32]["acpi_uid"] != 0:
        raise MadtError(f"BSP APIC 32 must keep ACPI Processor UID 0 (got {by_apic[32]['acpi_uid']})")
    mapped_uids = [by_apic[a]["acpi_uid"] for a in BSP_UID_ORDER if a in by_apic]
    if len(mapped_uids) != len(set(mapped_uids)):
        raise MadtError("ACPI Processor UID collision in the BSP mapping")
    return {"length": len(data), "x2apic": parsed["x2apic"], "local_apic": parsed["local_apic"],
            "processor_ids": ids, "bsp_uid": by_apic.get(32, {}).get("acpi_uid"), "oem_table_id": parsed["oem_table_id"]}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("inspect", "validate", "rewrite"):
        p = sub.add_parser(name)
        p.add_argument("--input", type=pathlib.Path, required=True)
        if name == "rewrite":
            p.add_argument("--output", type=pathlib.Path, required=True)
            p.add_argument("--drop", default="64,66")
            p.add_argument("--no-sort", action="store_true")
        if name == "validate":
            p.add_argument("--allow-type0", action="store_true")
            p.add_argument("--no-sort", action="store_true")
    args = ap.parse_args(argv)
    try:
        data = args.input.read_bytes()
        if args.cmd == "inspect":
            p = parse_madt(data)
            print(json.dumps({k: p[k] for k in ("length", "oem_table_id", "x2apic", "local_apic")}, indent=2))
            for e in p["entries"]:
                if e["kind"] != "other":
                    print(f"  {e['kind']:10s} apic={e.get('apic_id'):>10} uid={e.get('acpi_uid')}")
            return 0
        if args.cmd == "validate":
            info = validate(data, require_type9=not args.allow_type0, require_sorted=not args.no_sort)
            print(f"PASS: {args.input} ({info['x2apic']} Type 9, {info['local_apic']} Type 0, checksum OK)")
            return 0
        drop = tuple(int(x) for x in args.drop.split(",") if x.strip())
        out = rewrite(data, drop=drop, sort=not args.no_sort)
        validate(out, drop=drop, require_sorted=not args.no_sort)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="." + args.output.name + ".", suffix=".tmp", dir=str(args.output.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(out)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, args.output)
        except BaseException:
            pathlib.Path(tmp).unlink(missing_ok=True)
            raise
        print(f"PASS: wrote {args.output} ({len(out)} bytes, checksum 0x{out[9]:02x})")
        return 0
    except (MadtError, OSError, ValueError) as exc:
        print(f"x2apic_madt: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
