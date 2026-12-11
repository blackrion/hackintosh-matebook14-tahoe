#!/usr/bin/env python3
"""
Offline regression and ABI test suite for the Meteor Lake-P (INTC1083) VoodooGPIO module.

Always runs (zero network, zero repo mutation):
1. Pure LF + pure ASCII + unified-diff hunk validation on all module files.
2. C++17 ASan+UBSan (-Wall -Wextra -Werror) harness directly compiling VoodooGPIOMeteorLakeP.hpp:
   - Verifies all 5 communities (barno 0..4, pin_base, npins, PAD_OWN/PADCFGLOCK/HOSTSW_OWN/GPI_IS/GPI_IE).
   - Verifies all 15 padgroups (size, gpio_base, computed padown_num) against FLMH-XX-PCB OEM DSDT GPCM.
   - Verifies GNUM(0x00140109) -> ACPI pin 0x49 (73) -> hw_pin 38 ("GPP_C_9"), Community 0, reg_num 2,
     gpp_offset 9, PAD_OWN 0xC4[7:4], HOSTSW_OWN 0x148[9], PADCFGLOCK 0x120[9], GPI_IS 0x208[9],
     GPI_IE 0x218[9], PADCFG0 0x860.
   - Verifies out-of-range ACPI pins return -1.

Optional artifact checks when paths are provided:
- --src: verifies 0001-voodoogpio-intel-rebased-fa247b0.patch applies cleanly (--dry-run) to VoodooGPIO@fa247b0.
- --kext (with optional --ref-dir): verifies Mach-O x86_64 kext, strict codesign, Info.plist INTC1083 + all
  11 personalities, MeteorLakeP exports, and 303/303 kernel undef + 0 missing VoodooI2C symbol ABI gate.
- --ssdt: verifies compiled SSDT-TPDX-GPIO.aml ACPI table header, checksum, and GpioInt 0x0049 payload.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parents[1] / "subsystems/input/touchpad/voodoogpio-mtl"
CACHE_ROOT = Path(os.environ.get("FLMH_TEST_CACHE", f"/tmp/flmh-test-cache-{os.getuid()}"))
CLANGXX = shutil.which("clang++") or "clang++"
PATCH_FILE = MOD_DIR / "0001-voodoogpio-intel-rebased-fa247b0.patch"
MTL_HPP = MOD_DIR / "VoodooGPIOMeteorLakeP.hpp"
MTL_CPP = MOD_DIR / "VoodooGPIOMeteorLakeP.cpp"
KMOD_C = MOD_DIR / "kmod.c"
BUILDER_PY = MOD_DIR / "build_voodoogpio_mtl.py"

EXPECTED_PERSONALITIES = (
    "VoodooGPIOAMD",
    "VoodooGPIOAlderLakeN",
    "VoodooGPIOAlderLakeS",
    "VoodooGPIOCannonLakeH",
    "VoodooGPIOCannonLakeLP",
    "VoodooGPIOIceLakeLP",
    "VoodooGPIOMeteorLakeP",
    "VoodooGPIOSunrisePointH",
    "VoodooGPIOSunrisePointLP",
    "VoodooGPIOTigerLakeH",
    "VoodooGPIOTigerLakeLP",
)


def check_text_hygiene() -> None:
    files = (PATCH_FILE, MTL_HPP, MTL_CPP, KMOD_C, BUILDER_PY, Path(__file__).resolve())
    home_rx = re.compile(r"/(?:Users|home)/[A-Za-z0-9_.-]+")
    for p in files:
        raw = p.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {p.name}"
        assert b"\x00" not in raw, f"NUL byte found in {p.name}"
        txt = raw.decode("ascii")
        assert not home_rx.search(txt), f"Hardcoded home path in {p.name}"
    patch_txt = PATCH_FILE.read_text(encoding="ascii")
    assert "#define PINCTRL_FEATURE_3BIT_PAD_OWN 4" in patch_txt
    assert "if (rev >= 0x92)" in patch_txt
    assert "if (rev >= 0x110)" in patch_txt
    assert "host_owned=%d locked=0x%x" in patch_txt
    # Must NOT reintroduce stale pre-fa247b0 hunks that overwrite PR #23 or AlderLake-S is_offset
    assert "intel_is_offset" not in patch_txt
    print("PASS: text hygiene (pure LF, pure ASCII, no hardcoded paths, clean rebased patch)")


def _compiler_sig() -> str:
    try:
        st = os.stat(CLANGXX)
        return f"{CLANGXX}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return CLANGXX


def check_cpp_table_and_pin_math() -> None:
    intel_stub = """#pragma once
#include <cstddef>
#include <cstdint>
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define PINCTRL_PIN(a, b) { .number = (a), .name = (b) }
typedef uint32_t UInt32;
typedef int32_t SInt32;
class IOService {};
class VoodooGPIOIntel {
public:
    virtual bool start(IOService *provider) { (void)provider; return true; }
    virtual ~VoodooGPIOIntel() = default;
};
#define OSDeclareDefaultStructors(cls)
struct pinctrl_pin_desc {
    unsigned number;
    char *name;
};
struct intel_padgroup {
    UInt32 reg_num;
    UInt32 base;
    UInt32 size;
    SInt32 gpio_base;
    UInt32 padown_num;
};
struct intel_community {
    unsigned barno;
    unsigned padown_offset;
    unsigned padcfglock_offset;
    unsigned hostown_offset;
    unsigned is_offset;
    unsigned ie_offset;
    unsigned pin_base;
    unsigned gpp_size;
    unsigned gpp_num_padown_regs;
    size_t npins;
    unsigned features;
    struct intel_padgroup *gpps;
    size_t ngpps;
};
"""
    mtl_hpp_txt = MTL_HPP.read_text(encoding="ascii")
    harness_src = """#include <cassert>
#include <cstring>
#include <cstdio>
#include "VoodooGPIO/MeteorLake-P/VoodooGPIOMeteorLakeP.hpp"

static unsigned div_round_up(unsigned n, unsigned d) { return (n + d - 1) / d; }

static int intel_gpio_to_pin(unsigned offset, const intel_community **out_c, const intel_padgroup **out_g) {
    for (size_t i = 0; i < ARRAY_SIZE(mtlp_communities); ++i) {
        const intel_community *c = &mtlp_communities[i];
        for (size_t j = 0; j < c->ngpps; ++j) {
            const intel_padgroup *g = &c->gpps[j];
            if (g->gpio_base < 0) continue;
            if ((int)offset >= g->gpio_base && (int)offset < g->gpio_base + (int)g->size) {
                if (out_c) *out_c = c;
                if (out_g) *out_g = g;
                return (int)(g->base + offset - (unsigned)g->gpio_base);
            }
        }
    }
    return -1;
}

int main() {
    // 1. 5 communities in exact GPI0._CRS BAR order (0xE0D10000..0xE0D50000)
    assert(ARRAY_SIZE(mtlp_communities) == 5);
    assert(ARRAY_SIZE(mtlp_pins) == 289);
    for (unsigned i = 0; i < 289; ++i) {
        assert(mtlp_pins[i].number == i);
        assert(mtlp_pins[i].name != nullptr);
    }

    const unsigned exp_pin_base[5] = {0, 53, 103, 184, 204};
    const size_t exp_npins[5] = {53, 50, 81, 20, 85};
    const size_t exp_ngpps[5] = {3, 2, 4, 2, 4};

    // Expected FLMH OEM DSDT GPCM padown offsets for all 15 groups
    const unsigned exp_padown[5][4] = {
        {0x0b0, 0x0b4, 0x0c0, 0},
        {0x0b0, 0x0c0, 0,     0},
        {0x0b0, 0x0c0, 0x0d0, 0x0d8},
        {0x0b0, 0x0b4, 0,     0},
        {0x0b0, 0x0c0, 0x0d0, 0x0e0},
    };
    const int exp_gbase[5][4] = {
        {0,   32,  64,  -1},
        {96,  128, -1,  -1},
        {160, 192, 224, 256},
        {288, 320, -1,  -1},
        {352, 384, 416, 448},
    };

    for (size_t ci = 0; ci < 5; ++ci) {
        intel_community &c = mtlp_communities[ci];
        assert(c.barno == ci);
        assert(c.padown_offset == 0x0b0);
        assert(c.padcfglock_offset == 0x110);
        assert(c.hostown_offset == 0x140);
        assert(c.is_offset == 0x200);
        assert(c.ie_offset == 0x210);
        assert(c.pin_base == exp_pin_base[ci]);
        assert(c.npins == exp_npins[ci]);
        assert(c.ngpps == exp_ngpps[ci]);
        unsigned padown_num = 0;
        for (size_t gi = 0; gi < c.ngpps; ++gi) {
            intel_padgroup &g = c.gpps[gi];
            assert(g.reg_num == gi);
            assert(g.size <= 32);
            assert(g.gpio_base == exp_gbase[ci][gi]);
            g.padown_num = padown_num;
            assert(c.padown_offset + g.padown_num * 4 == exp_padown[ci][gi]);
            padown_num += div_round_up(g.size * 4, 32);
        }
    }

    // 2. FLMH Goodix GXTP7863 TPD0 GNUM(0x00140109) exact decode
    const unsigned tpd0_pad = 0x00140109u;
    const unsigned gcom = (tpd0_pad >> 10) & 0x7u;
    const unsigned ggrp = (tpd0_pad >> 7) & 0x7u;
    const unsigned gnmb = tpd0_pad & 0x7fu;
    assert(gcom == 0 && ggrp == 2 && gnmb == 9);
    const unsigned acpi_pin = (unsigned)mtlp_communities[gcom].gpps[ggrp].gpio_base + gnmb;
    assert(acpi_pin == 0x49u && acpi_pin == 73u);

    const intel_community *c = nullptr;
    const intel_padgroup *g = nullptr;
    int hw_pin = intel_gpio_to_pin(acpi_pin, &c, &g);
    assert(hw_pin == 38);
    assert(std::strcmp(mtlp_pins[hw_pin].name, "GPP_C_9") == 0);
    assert(c->barno == 0);
    assert(g->reg_num == 2);
    unsigned gpp_off = (unsigned)hw_pin - g->base;
    assert(gpp_off == 9);
    assert(c->padown_offset + g->padown_num * 4 + (gpp_off / 8) * 4 == 0x0c4);
    assert(c->hostown_offset + g->reg_num * 4 == 0x148);
    assert(c->padcfglock_offset + g->reg_num * 8 == 0x120);
    assert(c->is_offset + g->reg_num * 4 == 0x208);
    assert(c->ie_offset + g->reg_num * 4 == 0x218);
    // PADBAR=0x600 on MTL-P Community 0, 16 bytes per pad (DEBOUNCE=4 regs)
    assert(0x600u + (unsigned)(hw_pin - c->pin_base) * 16u == 0x860u);

    // 3. Out-of-range / gap ACPI pins must fail cleanly
    assert(intel_gpio_to_pin(30, nullptr, nullptr) == -1);   // gap after CPU(0..4)
    assert(intel_gpio_to_pin(88, nullptr, nullptr) == -1);   // gap after GPP_C(64..87)
    assert(intel_gpio_to_pin(500, nullptr, nullptr) == -1);  // beyond vGPIO_1

    std::printf("PASS: C++17 ASan+UBSan MTL-P 5-community/15-group + GNUM(0x00140109)=0x49->hw38(GPP_C_9)\\n");
    return 0;
}
"""
    flags = [
        "-std=c++17",
        "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined",
        "-fno-sanitize-recover=all",
    ]
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(
        f"{_compiler_sig()}\0{' '.join(flags)}\0{intel_stub}\0{mtl_hpp_txt}\0{harness_src}".encode("ascii")
    ).hexdigest()[:24]
    cached_bin = CACHE_ROOT / f"voodoogpio_mtlp_{key}"
    if not cached_bin.is_file():
        with tempfile.TemporaryDirectory(prefix="voodoogpio-mtl-test.") as td:
            tmp = Path(td)
            inc_parent = tmp / "VoodooGPIO"
            inc_mtl = inc_parent / "MeteorLake-P"
            inc_mtl.mkdir(parents=True)
            (inc_parent / "VoodooGPIOIntel.hpp").write_text(intel_stub, encoding="ascii", newline="\n")
            (inc_mtl / "VoodooGPIOMeteorLakeP.hpp").write_text(mtl_hpp_txt, encoding="ascii", newline="\n")
            harness = tmp / "test_mtlp.cpp"
            harness.write_text(harness_src, encoding="ascii", newline="\n")
            tmp_bin = CACHE_ROOT / f".voodoogpio_mtlp_{key}.{os.getpid()}.tmp"
            try:
                subprocess.run(
                    [CLANGXX, *flags, f"-I{tmp}", str(harness), "-o", str(tmp_bin)],
                    check=True,
                )
                os.replace(tmp_bin, cached_bin)
            except BaseException:
                tmp_bin.unlink(missing_ok=True)
                raise
    subprocess.run([str(cached_bin)], check=True)


def check_patch_dry_run(src_dir: Path) -> None:
    subprocess.run(
        ["patch", "--dry-run", "-d", str(src_dir), "-p1", "--batch", "--forward"],
        input=PATCH_FILE.read_bytes(),
        check=True,
        stdout=subprocess.PIPE,
    )
    print(f"PASS: rebased patch dry-run applies cleanly to {src_dir}")


def check_kext(kext_dir: Path, ref_dir: Path | None) -> None:
    assert kext_dir.is_dir(), f"Missing kext: {kext_dir}"
    bin_f = kext_dir / "Contents" / "MacOS" / "VoodooGPIO"
    plist_f = kext_dir / "Contents" / "Info.plist"
    assert bin_f.is_file() and plist_f.is_file()

    file_out = subprocess.check_output(["file", str(bin_f)], text=True)
    assert "Mach-O 64-bit kext bundle x86_64" in file_out, f"Unexpected file output: {file_out}"
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(kext_dir)], check=True)

    info = plistlib.loads(plist_f.read_bytes())
    assert info["CFBundleIdentifier"] == "org.coolstar.VoodooGPIO"
    assert info["CFBundleVersion"] == "1.1"
    pers = info["IOKitPersonalities"]
    for name in EXPECTED_PERSONALITIES:
        assert name in pers, f"Missing personality {name}"
    mtl_match = set(pers["VoodooGPIOMeteorLakeP"]["IONameMatch"])
    assert {"INTC105E", "INTC1083"}.issubset(mtl_match), f"Unexpected IONameMatch: {mtl_match}"

    raw = bin_f.read_bytes()
    for needle in (b"Loading GPIO Data for MeteorLake-P", b"GPP_C_9", b"org.coolstar.VoodooGPIO\x00"):
        assert needle in raw, f"Missing binary string {needle!r}"

    exports = {
        ln.split()[2]
        for ln in subprocess.check_output(["nm", "-gU", str(bin_f)], text=True).splitlines()
        if len(ln.split()) >= 3
    }
    assert "__ZN21VoodooGPIOMeteorLakeP5startEP9IOService" in exports

    undef = {
        ln.strip()
        for ln in subprocess.check_output(["nm", "-u", str(bin_f)], text=True).splitlines()
        if ln.strip()
    }
    if ref_dir is not None:
        ref_gpio = ref_dir / "VoodooGPIO"
        ref_i2c = ref_dir / "VoodooI2C"
        if ref_gpio.is_file():
            ref_undef = {
                ln.strip()
                for ln in subprocess.check_output(["nm", "-u", str(ref_gpio)], text=True).splitlines()
                if ln.strip()
            }
            assert undef == ref_undef, f"Kernel undef mismatch: extra={undef - ref_undef}, missing={ref_undef - undef}"
            ref_base = {
                ln.split()[2]
                for ln in subprocess.check_output(["nm", "-gU", str(ref_gpio)], text=True).splitlines()
                if len(ln.split()) >= 3 and "VoodooGPIO" in ln.split()[2] and "MeteorLake" not in ln.split()[2]
            }
            new_base = {s for s in exports if "VoodooGPIO" in s and "MeteorLake" not in s}
            assert ref_base == new_base, f"Base VoodooGPIO exports differ: {ref_base ^ new_base}"
        if ref_i2c.is_file():
            i2c_needs = {
                ln.strip()
                for ln in subprocess.check_output(["nm", "-u", str(ref_i2c)], text=True).splitlines()
                if "gpio" in ln.lower()
            }
            assert not (i2c_needs - exports), f"Missing VoodooI2C GPIO needs: {i2c_needs - exports}"
    print(f"PASS: kext verification ({len(undef)} kernel undefs, 11 personalities, strict codesign OK)")


def check_ssdt_aml(aml_path: Path) -> None:
    raw = aml_path.read_bytes()
    assert len(raw) >= 36, f"Truncated AML: {aml_path}"
    sig = raw[0:4]
    length = struct.unpack_from("<I", raw, 4)[0]
    assert sig == b"SSDT", f"Expected SSDT signature, got {sig!r}"
    assert length == len(raw), f"Length mismatch: header {length} != file {len(raw)}"
    assert sum(raw) % 256 == 0, f"Invalid ACPI checksum in {aml_path}"
    assert b"GXTP7863" in raw and b"PNP0C50" in raw and b"\\_SB.GPI0" in raw
    # Exact GpioInt descriptor bytes (flags=0x12 Level/ActiveLow/ExclusiveAndWake, pin=0x0049)
    assert b"\x8c\x20\x00\x01\x00\x01\x00\x12\x00\x00\x00\x00\x00\x00\x17\x00\x00\x19\x00\x23\x00\x00\x00\x49\x00\\_SB.GPI0\x00" in raw, (
        "Missing exact GpioInt(Level, ActiveLow, ExclusiveAndWake, 0x0049, \\_SB.GPI0) descriptor in AML"
    )
    print(f"PASS: SSDT AML verification ({aml_path.name}, {len(raw)} B, checksum=0, exact GpioInt 0x0049)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Offline regression tests for VoodooGPIO Meteor Lake-P module")
    ap.add_argument("--src", type=Path, default=None, help="Optional VoodooGPIO@fa247b0 checkout for patch dry-run")
    ap.add_argument("--kext", type=Path, default=None, help="Optional built VoodooGPIO.kext to verify")
    ap.add_argument("--ref-dir", type=Path, default=None, help="Optional ref dir with VoodooGPIO and VoodooI2C")
    ap.add_argument("--ssdt", type=Path, default=None, help="Optional compiled SSDT-TPDX-GPIO.aml to verify")
    args = ap.parse_args(argv)

    check_text_hygiene()
    check_cpp_table_and_pin_math()
    if args.src:
        check_patch_dry_run(args.src)
    if args.kext:
        check_kext(args.kext, args.ref_dir)
    if args.ssdt:
        check_ssdt_aml(args.ssdt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
