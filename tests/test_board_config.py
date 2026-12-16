#!/usr/bin/env python3
"""Board parameters: one JSON source of truth, one C header, and the graphics slices in sync."""
from __future__ import annotations

import json
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent


def _header_macros(text: str) -> dict[str, str]:
    out = {}
    for m in re.finditer(r"^#define\s+(\w+)\s+(.+?)\s*(?:/\*.*)?$", text, re.M):
        out[m.group(1)] = m.group(2).strip()
    return out


def test_board_json_and_header_match() -> str:
    cfg = json.loads((REPO / "platform/board/flmh_board_mtl.json").read_text(encoding="utf-8"))
    hdr = _header_macros((REPO / "subsystems/display-kms/board/flmh_board_mtl.h").read_text(encoding="utf-8"))
    assert cfg["board"] == "FLMH-XX-PCB"
    assert hdr["FLMH_BOARD_VENDOR_ID"].lower() == cfg["vendor_id"].lower()
    assert hdr["FLMH_BOARD_DEVICE_ID_MTL"].lower() == cfg["primary_device_id"].lower()
    assert hdr["FLMH_BOARD_DEVICE_ID_MTL_67"].lower() == cfg["device_ids"][1].lower()
    assert hdr["FLMH_BOARD_DEVICE_ID_MTL_ALT"].lower() == cfg["device_ids"][2].lower()
    assert int(hdr["FLMH_BOARD_PANEL_WIDTH"]) == cfg["panel"]["width"]
    assert int(hdr["FLMH_BOARD_PANEL_HEIGHT"]) == cfg["panel"]["height"]
    assert int(hdr["FLMH_BOARD_PANEL_REFRESH_HZ"]) == cfg["panel"]["refresh_hz"]
    assert int(hdr["FLMH_BOARD_BOOST_US"]) == cfg["power"]["late_frame_boost_us"] == 5800
    assert int(hdr["FLMH_BOARD_BACKLIGHT_MIN_PCT"]) == cfg["power"]["backlight_min_percent"]
    assert int(hdr["FLMH_BOARD_OLED_BLANK_PCT"]) == cfg["power"]["oled_blank_percent"]
    return "PASS: board JSON, C header and 120 Hz boost policy agree"


def test_slices_use_board_parameters() -> str:
    s1 = (REPO / "subsystems/display-kms/patches/slices/01-board-identity.patch").read_text(encoding="utf-8")
    s3 = (REPO / "subsystems/display-kms/patches/slices/03-boot-display-handoff.patch").read_text(encoding="utf-8")
    assert "flmh_board_mtl.h" in s1, "slice 01 must add/include the board header"
    assert "FLMH_BOARD_DEVICE_ID_MTL" in s1 and "FLMH_BOARD_DEVICE_ID_MTL_ALT" in s1, \
        "slice 01 must use the board macros for the plugin PCI gate"
    assert "0x7d55" not in "\n".join(l[1:] for l in s1.splitlines() if l.startswith("+") and "deviceID" in l), \
        "plugin identity gate must not keep a raw 0x7d55 literal"
    assert "FLMH_BOARD_BOOST_US" in s3, "slice 03 must use the board boost macro"
    s3_added = "\n".join(l[1:] for l in s3.splitlines() if l.startswith("+") and not l.startswith("+++"))
    assert "gIopXeBoostUs = 3000" not in s3_added, "the 240 Hz 3000 us default must be gone"
    assert "/private/tmp/xemtl-no-selfsnap" not in (REPO / "subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch").read_text(encoding="utf-8"), \
        "the deprecated /tmp selfsnap sentinel must not return"
    assert not (REPO / "subsystems/display-kms/patches/com.flmh.gpu-boost.plist").exists(), \
        "the external gpu-boost LaunchDaemon must be gone"
    return "PASS: slices consume FLMH_BOARD_* and the deprecated boost/selfsnap files are gone"


def main() -> int:
    print(test_board_json_and_header_match())
    print(test_slices_use_board_parameters())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
