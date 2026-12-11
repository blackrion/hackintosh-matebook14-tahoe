#!/usr/bin/env python3
"""EDO142 EDID -> ICC v2/v4 header, primaries and white-point tags."""
from __future__ import annotations

import pathlib
import struct
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "display-kms"))

import edo142_icc  # noqa: E402


def _edid() -> bytes:
    b = bytearray(128)
    b[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    bits = (ord("F") - 64) << 10 | (ord("L") - 64) << 5 | (ord("M") - 64)
    b[8], b[9] = bits >> 8, bits & 0xFF
    b[10], b[11] = 0x42, 0x01           # product 0142
    b[21], b[22] = 30, 20               # 300 x 200 mm
    struct.pack_into("<H", b, 54, 33178)  # 60 Hz fallback timing; board policy keeps 120 Hz
    b[56], b[57], b[58] = 0x40, 0x00, 0xB0
    b[59], b[60], b[61] = 0x80, 0x00, 0x70
    b[127] = (-sum(b[:127])) & 0xFF
    return bytes(b)


def _sf32(data: bytes, off: int) -> tuple[float, float, float]:
    vals = struct.unpack_from(">iii", data, off + 8)
    return tuple(v / 65536.0 for v in vals)


def test_edid_parse() -> str:
    edid = edo142_icc.parse_edid(_edid())
    assert edid["manufacturer"] == "FLM"
    assert edid["product"] == "0142"
    assert (edid["width_cm"], edid["height_cm"]) == (30, 20)
    assert (edid["width"], edid["height"]) == (2880, 1920)
    assert 59.9 <= edid["refresh_hz"] <= 60.1
    return "PASS: EDO142 EDID identity, 300x200 mm size and 2880x1920 timing parse"


def test_icc_v2_v4_headers_and_tags() -> str:
    panel = edo142_icc.panel_from_policy()
    assert panel["width"] == 2880 and panel["height"] == 1920 and panel["refresh_hz"] == 120
    for version, desc_type, ver_hex in ((4, "mluc", "04300000"), (2, "desc", "02400000")):
        data = edo142_icc.make_profile(panel, version)
        info = edo142_icc.inspect_icc(data)
        assert info["version"] == ver_hex
        assert info["size"] == len(data)
        assert info["class"] == "mntr" and info["color_space"] == "RGB " and info["pcs"] == "XYZ "
        assert set(["desc", "cprt", "wtpt", "rXYZ", "gXYZ", "bXYZ", "rTRC", "gTRC", "bTRC", "chad"]).issubset(info["tags"])
        assert info["tags"]["desc"]["type"] == desc_type
        if version == 2:
            off = info["tags"]["desc"]["offset"]
            ascii_count = struct.unpack_from(">I", data, off + 8)[0]
            assert ascii_count == len(panel["description"]) + 1
            assert data[off + 12:off + 12 + ascii_count] == panel["description"].encode("ascii") + b"\0"
            unicode_lang, unicode_count = struct.unpack_from(">II", data, off + 12 + ascii_count)
            assert unicode_lang == 0 and unicode_count == 0
            script_off = off + 12 + ascii_count + 4 + 4 + 2 * unicode_count
            assert struct.unpack_from(">H", data, script_off)[0] == 0
            assert data[script_off + 2] == 0
            assert len(data[script_off + 3:script_off + 3 + 67]) == 67
            assert info["tags"]["desc"]["size"] == 12 + ascii_count + 4 + 4 + 2 * unicode_count + 2 + 1 + 67
        assert data[36:40] == b"acsp"
        assert any(data[84:100]), "profile ID must be populated"
        wtpt = _sf32(data, info["tags"]["wtpt"]["offset"])
        assert abs(wtpt[0] - 0.9642) < 0.001 and abs(wtpt[1] - 1.0) < 0.001 and abs(wtpt[2] - 0.8249) < 0.001
        rxyz = _sf32(data, info["tags"]["rXYZ"]["offset"])
        assert abs(rxyz[0] - 0.4361) < 0.002 and abs(rxyz[1] - 0.2225) < 0.002 and abs(rxyz[2] - 0.0139) < 0.002
        assert edo142_icc.make_profile(panel, version) == data, "profile output must be deterministic"
    return "PASS: ICC v2/v4 headers, D50 white point, sRGB primaries and required tags are valid"


def test_generator_cli_writes_only_requested_path() -> str:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        out = pathlib.Path(td) / "EDO142.icc"
        rc = edo142_icc.main(["--edid", str(pathlib.Path(td) / "edid.bin"), "--out", str(out)])
        # The EDID file does not exist yet, so the CLI must fail cleanly, not write a partial profile.
        assert rc == 2 and not out.exists()
    return "PASS: ICC CLI fails cleanly on a missing EDID and writes no partial profile"


def main() -> int:
    print(test_edid_parse())
    print(test_icc_v2_v4_headers_and_tags())
    print(test_generator_cli_writes_only_requested_path())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
