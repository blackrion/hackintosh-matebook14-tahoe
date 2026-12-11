#!/usr/bin/env python3
"""Isolated deterministic regression test for build_cpufriend_flmh.py."""

from __future__ import annotations

import pathlib
import plistlib
import struct
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402
import _paths  # noqa: F401,E402

import build_cpufriend_flmh as mod


def diff_offsets(a: bytes, b: bytes) -> list[int]:
    assert len(a) == len(b)
    return [i for i in range(len(a)) if a[i] != b[i]]


def main() -> int:
    assert mod.STOCK_MBP161_PLIST.is_file(), f"Missing stock plist {mod.STOCK_MBP161_PLIST}"
    stock = plistlib.loads(mod.STOCK_MBP161_PLIST.read_bytes())
    stock_fvs = stock["IOPlatformPowerProfile"]["FrequencyVectors"]

    with tempfile.TemporaryDirectory(prefix="cpufriend-test-") as td:
        tmp = pathlib.Path(td)

        # 1. Build T2b profile from stock Apple MacBookPro16,1 plist
        out1 = tmp / "CPUFriendDataProvider.kext"
        res1 = mod.build_kext(mod.STOCK_MBP161_PLIST, out1)
        assert res1["fv_count"] == len(stock_fvs) == 3
        assert res1["cpu_floor"] == (1000, 600)

        built1 = plistlib.loads((out1 / "Contents/Info.plist").read_bytes())
        assert built1["CFBundleIdentifier"] == "org.acidanthera.driver.CPUFriendDataProvider"
        pers = built1["IOKitPersonalities"]["CPUFriendDataProvider"]
        assert pers["IOClass"] == "AppleACPICPU"
        inner1 = plistlib.loads(pers["cf-frequency-data"])
        assert inner1["IOPlatformPowerProfile"]["CPUFloor"] == 600

        # Exact byte-level check against stock Apple MacBookPro16,1 (only LFM @0x04 and io_epp_boost @0x1d54 differ!)
        for idx, (orig, new) in enumerate(zip(stock_fvs, inner1["IOPlatformPowerProfile"]["FrequencyVectors"])):
            offs = diff_offsets(orig, new)
            assert offs == [0x04, 0x1D54], f"FV[{idx}] unexpected diff offsets: {[hex(x) for x in offs]}"
            assert struct.unpack_from("<I", new, 0x04)[0] == 0x06
            assert struct.unpack_from("<I", new, 0x1BEC)[0] == 0x05
            assert struct.unpack_from("<I", new, 0x1C34)[0] == 0x80
            assert struct.unpack_from("<I", new, 0x1D54)[0] == 0x60

        # 2. Rebuild from an aggressive 0x20 kext -> identical byte-for-byte cf-frequency-data!
        aggr = tmp / "Aggressive.kext"
        mod.build_kext(mod.STOCK_MBP161_PLIST, aggr, lfm=0x0C, epp=0x20, perf_bias=0x01, io_epp_boost=0x20, cpu_floor=1000)
        out2 = tmp / "Rebuilt.kext"
        mod.build_kext(aggr, out2, lfm=0x06, epp=0x80, perf_bias=0x05, io_epp_boost=0x60)
        cf1 = built1["IOKitPersonalities"]["CPUFriendDataProvider"]["cf-frequency-data"]
        cf2 = plistlib.loads((out2 / "Contents/Info.plist").read_bytes())["IOKitPersonalities"]["CPUFriendDataProvider"]["cf-frequency-data"]
        assert cf1 == cf2, "Rebuilding from existing kext must produce byte-identical cf-frequency-data"

        # 3. Negative test: corrupted tag in FrequencyVector must fail loudly
        bad_fv = bytearray(stock_fvs[0])
        bad_fv[0x1C20:0x1C23] = b"xxx"
        failed = False
        try:
            mod.patch_frequency_vector(bytes(bad_fv), 0x06, 0x80, 0x05, 0x60)
        except ValueError:
            failed = True
        assert failed, "Corrupted 'epp' tag must raise ValueError"

        # 4. Negative test: out-of-range LFM rejected
        failed = False
        try:
            mod.build_kext(mod.STOCK_MBP161_PLIST, tmp / "Bad.kext", lfm=0x01)
        except ValueError:
            failed = True
        assert failed, "Out-of-range LFM must raise ValueError"

    print("PASS: CPUFriendDataProvider T2b builder + byte-level + negative regression tests (4/4)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
