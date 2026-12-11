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
    assert x2apic_madt.validate(ARTIFACT.read_bytes())["x2apic"] == val["x2apic"]
    return "PASS: native APIC -> x2APIC rewrite drops 64/66, preserves Type 9 and re-checksums"


def test_type9_not_converted_and_type0_preserved() -> str:
    data = _table([_x2(0, 0), _x2(64, 16), _x2(9, 1), _x2(66, 17), _local(5, 32)])
    out = x2apic_madt.rewrite(data)
    parsed = x2apic_madt.parse_madt(out)
    assert parsed["x2apic"] == 2 and parsed["local_apic"] == 1
    assert [e["apic_id"] for e in parsed["entries"] if e["type"] == 9] == [0, 9]
    assert [e["apic_id"] for e in parsed["entries"] if e["type"] == 0] == [32]
    assert sum(out) & 0xFF == 0
    return "PASS: rewrite keeps Type 9 records as Type 9, preserves a native Type 0 record and sorts by APIC ID"


def test_cli_and_checksum_reject() -> str:
    with tempfile.TemporaryDirectory() as td:
        out = pathlib.Path(td) / "out.aml"
        r = subprocess.run([sys.executable, str(REPO / "subsystems/acpi/x2apic_madt.py"), "rewrite",
                            "--input", str(NATIVE), "--output", str(out)], capture_output=True, text=True)
        assert r.returncode == 0 and out.is_file()
        v = subprocess.run([sys.executable, str(REPO / "subsystems/acpi/x2apic_madt.py"), "validate",
                            "--input", str(out)], capture_output=True, text=True)
        assert v.returncode == 0 and "Type 9" in v.stdout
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
    print(test_cli_and_checksum_reject())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
