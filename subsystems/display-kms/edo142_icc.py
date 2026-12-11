#!/usr/bin/env python3
"""Generate a standards-shaped ColorSync ICC profile for the EDO142 OLED panel.

The profile uses the panel's EDID identity (manufacturer/product/physical size, optional preferred timing) and the
FLMH board primaries: sRGB primaries adapted to the D50 PCS, D65 white, gamma 2.2.  Both ICC v2 and v4 headers are
supported so ColorSync and Mesa/colord tooling can read the same file.

  python3 subsystems/display-kms/edo142_icc.py --edid edid.bin --out EDO142.icc
  python3 subsystems/display-kms/edo142_icc.py --policy platform/board/flmh_longevity.json --version 2 --out EDO142-v2.icc

This is an offline generator: it only writes the path given to `--out`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import struct
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = ROOT / "platform" / "board" / "flmh_longevity.json"

# sRGB primaries adapted to D50 (ICC PCS), and the D50 white point.
R_XYZ = (0.4360747, 0.2225045, 0.0139322)
G_XYZ = (0.3850649, 0.7168786, 0.0971045)
B_XYZ = (0.1430804, 0.0606169, 0.7141733)
D50 = (0.9642, 1.0000, 0.8249)
BRADFORD_D65_TO_D50 = (
    1.0478112, 0.0228866, -0.0501270,
    0.0295424, 0.9904844, -0.0170491,
    -0.0092345, 0.0150436, 0.7521316,
)


class IccError(RuntimeError):
    pass


def _sf32(x: float) -> bytes:
    return struct.pack(">i", int(round(x * 65536.0)))


def _mluc(text: str) -> bytes:
    raw = text.encode("utf-16-be")
    return b"mluc" + b"\0" * 4 + struct.pack(">II", 1, 12) + struct.pack(">HHII", 0x656E, 0x5553, len(raw), 28) + raw


def _textdesc(text: str) -> bytes:
    """ICC v2 textDescriptionType: ASCII length, ASCII+NUL, Unicode language/count, ScriptCode tail."""
    raw = text.encode("ascii", "replace") + b"\0"
    return (b"desc" + b"\0" * 4 + struct.pack(">I", len(raw)) + raw
            + struct.pack(">II", 0, 0)          # Unicode language code, Unicode count
            + struct.pack(">H", 0) + b"\0"      # ScriptCode code, ScriptCode count
            + b"\0" * 67)                       # fixed ScriptCode string


def _xyz(v: tuple[float, float, float]) -> bytes:
    return b"XYZ " + b"\0" * 4 + b"".join(_sf32(x) for x in v)


def _curv(gamma: float) -> bytes:
    return b"curv" + b"\0" * 4 + struct.pack(">IH", 1, int(round(gamma * 256.0)))


def _chad() -> bytes:
    return b"sf32" + b"\0" * 4 + b"".join(_sf32(x) for x in BRADFORD_D65_TO_D50)


def parse_edid(data: bytes) -> dict:
    if len(data) < 128:
        raise IccError("EDID must be at least 128 bytes")
    if data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        raise IccError("EDID header is missing")
    if sum(data[:128]) & 0xFF:
        raise IccError("EDID base-block checksum is invalid")
    mfg_bits = (data[8] << 8) | data[9]
    mfg = "".join(chr(((mfg_bits >> shift) & 0x1F) + ord("A") - 1) for shift in (10, 5, 0))
    product = data[10] | (data[11] << 8)
    width_cm, height_cm = data[21], data[22]
    out = {"manufacturer": mfg.strip(), "product": f"{product:04x}", "width_cm": width_cm, "height_cm": height_cm,
           "width": None, "height": None, "refresh_hz": None}
    # Preferred detailed timing descriptor at byte 54.
    pclk_10khz = data[54] | (data[55] << 8)
    ha = data[56] | ((data[58] & 0xF0) << 4)
    hb = data[57] | ((data[58] & 0x0F) << 8)
    va = data[59] | ((data[61] & 0xF0) << 4)
    vb = data[60] | ((data[61] & 0x0F) << 8)
    if pclk_10khz and ha and va:
        htotal, vtotal = ha + hb, va + vb
        out["width"], out["height"] = ha, va
        if htotal and vtotal:
            out["refresh_hz"] = round((pclk_10khz * 10000.0) / (htotal * vtotal), 1)
    return out


def panel_from_policy(policy_path: pathlib.Path = POLICY) -> dict:
    data = json.loads(policy_path.read_text(encoding="utf-8"))
    panel = data["panel"]
    icc = data["icc"]
    return {
        "name": panel["name"], "width": panel["width"], "height": panel["height"],
        "refresh_hz": panel["refresh_hz"], "width_mm": panel["width_mm"], "height_mm": panel["height_mm"],
        "description": icc["description"], "manufacturer": icc["manufacturer"], "model": icc["model"],
        "gamma": float(icc["gamma"]), "version": int(icc["version"]),
    }


def _header(size: int, version: int, created: datetime, manufacturer: str, model: str) -> bytearray:
    h = bytearray(128)
    struct.pack_into(">I", h, 0, size)
    h[4:8] = b"none"
    struct.pack_into(">I", h, 8, 0x04300000 if version == 4 else 0x02400000)
    h[12:16] = b"mntr"
    h[16:20] = b"RGB "
    h[20:24] = b"XYZ "
    struct.pack_into(">6H", h, 24, created.year, created.month, created.day, created.hour, created.minute, created.second)
    h[36:40] = b"acsp"
    h[40:44] = b"APPL"
    h[48:52] = manufacturer.encode("ascii", "replace")[:4].ljust(4)
    h[52:56] = model.encode("ascii", "replace")[:4].ljust(4)
    struct.pack_into(">I", h, 64, 0)  # perceptual
    for i, v in enumerate((0x0000F6D6, 0x00010000, 0x0000D32D)):
        struct.pack_into(">I", h, 68 + i * 4, v)
    h[80:84] = b"FLMH"
    return h


def make_profile(panel: dict, version: int = 4, created: datetime | None = None) -> bytes:
    if version not in (2, 4):
        raise IccError("ICC version must be 2 or 4")
    created = created or datetime(2026, 12, 11, tzinfo=timezone.utc)
    desc = panel["description"]
    tags = [
        (b"desc", _textdesc(desc) if version == 2 else _mluc(desc)),
        (b"cprt", _textdesc("Public domain / FLMH White-Mac LTS") if version == 2 else _mluc("Public domain / FLMH White-Mac LTS")),
        (b"wtpt", _xyz(D50)),
        (b"rXYZ", _xyz(R_XYZ)),
        (b"gXYZ", _xyz(G_XYZ)),
        (b"bXYZ", _xyz(B_XYZ)),
        (b"rTRC", _curv(panel["gamma"])),
        (b"gTRC", _curv(panel["gamma"])),
        (b"bTRC", _curv(panel["gamma"])),
        (b"chad", _chad()),
    ]
    offset = 128 + 4 + 12 * len(tags)
    table = bytearray(struct.pack(">I", len(tags)))
    body = bytearray()
    for sig, data in tags:
        while offset % 4:
            body.append(0)
            offset += 1
        table += sig + struct.pack(">II", offset, len(data))
        body += data
        offset += len(data)
    total = 128 + len(table) + len(body)
    header = _header(total, version, created, panel["manufacturer"], panel["model"])
    profile = bytes(header) + bytes(table) + bytes(body)
    # ICC profile ID: MD5 with the ID, flags and rendering intent zeroed.
    digest_src = bytearray(profile)
    digest_src[44:48] = b"\0" * 4
    digest_src[64:68] = b"\0" * 4
    digest_src[84:100] = b"\0" * 16
    profile = bytearray(profile)
    profile[84:100] = hashlib.md5(digest_src).digest()
    return bytes(profile)


def inspect_icc(data: bytes) -> dict:
    if len(data) < 132 or data[36:40] != b"acsp":
        raise IccError("not an ICC profile")
    size = struct.unpack_from(">I", data, 0)[0]
    if size != len(data):
        raise IccError(f"header size {size} != file size {len(data)}")
    count = struct.unpack_from(">I", data, 128)[0]
    tags = {}
    for i in range(count):
        off = 132 + i * 12
        sig = data[off:off + 4]
        toff, tlen = struct.unpack_from(">II", data, off + 4)
        tags[sig.decode("ascii", "replace")] = {"offset": toff, "size": tlen, "type": data[toff:toff + 4].decode("ascii", "replace")}
    return {"size": size, "version": f"{data[8]:02x}{data[9]:02x}{data[10]:02x}{data[11]:02x}",
            "class": data[12:16].decode("ascii", "replace"), "color_space": data[16:20].decode("ascii", "replace"),
            "pcs": data[20:24].decode("ascii", "replace"), "tags": tags}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--edid", type=pathlib.Path, help="EDO142 EDID base block (128 bytes)")
    ap.add_argument("--policy", type=pathlib.Path, default=POLICY)
    ap.add_argument("--version", type=int, choices=(2, 4), default=None)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        panel = panel_from_policy(args.policy)
        edid = None
        if args.edid:
            edid = parse_edid(args.edid.read_bytes())
            panel["manufacturer"] = edid["manufacturer"] or panel["manufacturer"]
            panel["model"] = edid["product"].upper()[:4] or panel["model"]
            if edid.get("width") and edid.get("height"):
                panel["width"], panel["height"] = edid["width"], edid["height"]
            if edid.get("refresh_hz") and 100 <= edid["refresh_hz"] <= 144:
                panel["refresh_hz"] = edid["refresh_hz"]
            elif edid.get("refresh_hz"):
                # An EDID detailed-timing field is limited to 655.35 MHz pixel clock; eDP panels often omit 120 Hz.
                # Keep the board policy refresh (120 Hz) instead of accepting a lower fallback timing.
                pass
            if edid.get("width_cm") and edid.get("height_cm"):
                panel["width_mm"], panel["height_mm"] = edid["width_cm"] * 10, edid["height_cm"] * 10
        version = args.version or panel["version"]
        data = make_profile(panel, version)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(data)
        info = inspect_icc(data)
        if args.json:
            print(json.dumps({"panel": panel, "icc": info}, indent=2, sort_keys=True))
        else:
            print(f"PASS: wrote {args.out} ({len(data)} bytes, ICC {info['version']}, {len(info['tags'])} tags)")
        return 0
    except (IccError, OSError, json.JSONDecodeError) as exc:
        print(f"edo142_icc: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
