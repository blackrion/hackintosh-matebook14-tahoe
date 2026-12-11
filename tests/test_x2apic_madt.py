#!/usr/bin/env python3
"""Native Type 9 x2APIC MADT rewrite: drop LP-E 64/66, preserve Type 9, sort and re-checksum."""
from __future__ import annotations

import pathlib
import struct
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "acpi"))

import x2apic_madt  # noqa: E402

NATIVE = REPO / "subsystems/acpi/artifacts/dump/APIC.aml"
ARTIFACT = REPO / "subsystems/acpi/artifacts/APIC-x2APIC-NMI.aml"


def _table(entries: list[bytes]) -> bytes:
    body = b"".join(entries)
    data = bytearray(44 + len(body))
    data[0:4] = b"APIC"
    struct.pack_into("<I", data, 4, len(data))
    data[10:16] = b"TEST  "
    data[16:24] = b"TESTMADT"
    data[36:40] = struct.pack("<I", 0xFEE00000)
    struct.pack_into("<I", data, 40, 1)
    data[44:] = body
    data[9] = 0
    data[9] = (-sum(data)) & 0xFF
    return bytes(data)


def _x2(apic: int, uid: int, flags: int = 1) -> bytes:
    return struct.pack("<BBHIII", 9, 16, 0, apic, flags, uid)


def _local(acpi_id: int, apic: int, flags: int = 1) -> bytes:
    return struct.pack("<BBBB", 0, 8, acpi_id, apic) + struct.pack("<I", flags)


def test_native_rewrite() -> str:
    native = NATIVE.read_bytes()
    info = x2apic_madt.parse_madt(native)
    assert info["x2apic"] > 0 and info["local_apic"] == 0
    ids = [e["apic_id"] for e in info["entries"] if e["type"] == 9]
    assert 64 in ids and 66 in ids
    out = x2apic_madt.rewrite(native)
    val = x2apic_madt.validate(out)
    assert val["x2apic"] == info["x2apic"] - 2
    assert 64 not in val["processor_ids"] and 66 not in val["processor_ids"]
    assert val["processor_ids"] == sorted(val["processor_ids"])
    assert val["bsp_uid"] == 0, "BSP APIC 32 must keep ACPI Processor UID 0 (CP00)"
    parsed = x2apic_madt.parse_madt(out)
    by_apic = {e["apic_id"]: e["acpi_uid"] for e in parsed["entries"] if e["type"] == 9}
    assert by_apic[32] == 0 and by_apic[0] == 1 and by_apic[41] == 15
    assert x2apic_madt.validate(ARTIFACT.read_bytes())["x2apic"] == val["x2apic"]
    return "PASS: native APIC -> x2APIC rewrite drops 64/66, keeps BSP APIC32/UID0 and re-checksums"


def test_type9_not_converted_and_type0_preserved() -> str:
    data = _table([_x2(0, 0), _x2(64, 16), _x2(9, 1), _x2(66, 17), _local(5, 32)])
    out = x2apic_madt.rewrite(data)
    parsed = x2apic_madt.parse_madt(out)
    assert parsed["x2apic"] == 2 and parsed["local_apic"] == 1
    assert [e["apic_id"] for e in parsed["entries"] if e["type"] == 9] == [0, 9]
    assert [e["apic_id"] for e in parsed["entries"] if e["type"] == 0] == [32]
    assert {e["apic_id"]: e["acpi_uid"] for e in parsed["entries"] if e["type"] == 9}[0] == 1
    assert {e["apic_id"]: e["acpi_uid"] for e in parsed["entries"] if e["type"] == 0}[32] == 0
    assert sum(out) & 0xFF == 0
    return "PASS: rewrite keeps Type 9 as Type 9, remaps Type 0/9 UIDs and sorts processor records"


def test_strict_lengths_duplicates_and_no_sort() -> str:
    bad0 = _table([struct.pack("<BBBB", 0, 9, 0, 32) + b"\0" * 5])
    try:
        x2apic_madt.parse_madt(bad0)
    except x2apic_madt.MadtError as exc:
        assert "Type 0 entry length 9" in str(exc)
    else:
        raise AssertionError("Type 0 length != 8 must be rejected")
    bad9 = _table([struct.pack("<BBHII", 9, 15, 0, 32, 1) + b"\0" * 5])
    try:
        x2apic_madt.parse_madt(bad9)
    except x2apic_madt.MadtError as exc:
        assert "Type 9 entry length 15" in str(exc)
    else:
        raise AssertionError("Type 9 length != 16 must be rejected")
    dup = _table([_x2(5, 0), _x2(5, 1)])
    try:
        x2apic_madt.parse_madt(dup)
    except x2apic_madt.MadtError as exc:
        assert "duplicate processor APIC ID 5" in str(exc)
    else:
        raise AssertionError("duplicate APIC IDs must be rejected")
    placeholder = _table([_x2(0xFFFFFFFF, 18), _x2(0xFFFFFFFF, 19)])
    x2apic_madt.parse_madt(placeholder)   # disabled placeholders may repeat
    unsorted = x2apic_madt.rewrite(_table([_x2(9, 1), _x2(0, 0)]), sort=False)
    x2apic_madt.validate(unsorted, require_sorted=False)
    try:
        x2apic_madt.validate(unsorted)
    except x2apic_madt.MadtError as exc:
        assert "ascending order" in str(exc)
    else:
        raise AssertionError("default validate must require sorted APIC IDs")
    return "PASS: exact Type 0/9 lengths, duplicate rejection and --no-sort validation are enforced"


def test_cli_and_checksum_reject() -> str:
    with tempfile.TemporaryDirectory() as td:
        out = pathlib.Path(td) / "out.aml"
        r = subprocess.run([sys.executable, str(REPO / "subsystems/acpi/x2apic_madt.py"), "rewrite",
                            "--input", str(NATIVE), "--output", str(out)], capture_output=True, text=True)
        assert r.returncode == 0 and out.is_file()
        v = subprocess.run([sys.executable, str(REPO / "subsystems/acpi/x2apic_madt.py"), "validate",
                            "--input", str(out)], capture_output=True, text=True)
        assert v.returncode == 0 and "Type 9" in v.stdout
        assert not list(out.parent.glob(".out.aml.*.tmp"))
        unsorted = pathlib.Path(td) / "unsorted.aml"
        r2 = subprocess.run([sys.executable, str(REPO / "subsystems/acpi/x2apic_madt.py"), "rewrite",
                             "--input", str(NATIVE), "--output", str(unsorted), "--no-sort"], capture_output=True, text=True)
        assert r2.returncode == 0
        v2 = subprocess.run([sys.executable, str(REPO / "subsystems/acpi/x2apic_madt.py"), "validate",
                             "--input", str(unsorted), "--no-sort"], capture_output=True, text=True)
        assert v2.returncode == 0
        bad = bytearray(out.read_bytes()); bad[9] ^= 0xFF
        try:
            x2apic_madt.validate(bytes(bad))
        except x2apic_madt.MadtError as exc:
            assert "checksum" in str(exc)
        else:
            raise AssertionError("a corrupted checksum must be rejected")
    return "PASS: x2APIC CLI rewrite/validate works and a bad checksum is rejected"


def main() -> int:
    print(test_native_rewrite())
    print(test_type9_not_converted_and_type0_preserved())
    print(test_strict_lengths_duplicates_and_no_sort())
    print(test_cli_and_checksum_reject())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
