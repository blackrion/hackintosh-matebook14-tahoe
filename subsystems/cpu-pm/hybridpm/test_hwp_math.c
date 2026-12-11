// Host test for hwp_math.h: cc -std=c11 test_hwp_math.c && ./a.out
#include <stdio.h>
#include "hwp_math.h"
static int fails;
static void eq(const char *what, uint64_t got, uint64_t want) {
    if (got != want) { printf("FAIL %s: got 0x%llx want 0x%llx\n", what, (unsigned long long)got, (unsigned long long)want); fails++; }
}
static uint64_t req(uint32_t min, uint32_t max, uint32_t des, uint32_t epp) {
    return (uint64_t)min | ((uint64_t)max << 8) | ((uint64_t)des << 16) | ((uint64_t)epp << 24);
}
int main(void) {
    // P-core (highest 56): XCPM asks max 45, desired 45 -> 56/56; desired 30 -> 37 (30*56/45 = 37.3)
    eq("pcore full", flmh_hwp_rescale(req(4, 45, 45, 0x80), 56, -1), req(4, 56, 56, 0x80));
    eq("pcore mid", flmh_hwp_rescale(req(4, 45, 30, 0x80), 56, -1), req(4, 56, 37, 0x80));
    eq("pcore desired 0 (autonomous)", flmh_hwp_rescale(req(4, 45, 0, 0x80), 56, -1), req(4, 56, 0, 0x80));
    // E-core (highest 36 < 45): untouched; EPP still applied when asked
    eq("ecore untouched", flmh_hwp_rescale(req(4, 45, 45, 0x80), 36, -1), req(4, 45, 45, 0x80));
    eq("ecore epp", flmh_hwp_rescale(req(4, 45, 45, 0x80), 36, 64), req(4, 45, 45, 64));
    eq("pcore + epp 0", flmh_hwp_rescale(req(4, 45, 45, 0x80), 56, 0), req(4, 56, 56, 0));
    // package control and bogus capability values are left alone
    eq("pkg control", flmh_hwp_rescale(req(4, 45, 45, 0x80) | FLMH_HWP_PKG_CONTROL, 56, 0), req(4, 45, 45, 0x80) | FLMH_HWP_PKG_CONTROL);
    eq("highest 0xff", flmh_hwp_rescale(req(4, 45, 45, 0x80), 0xff, -1), req(4, 45, 45, 0x80));
    eq("max 0", flmh_hwp_rescale(req(4, 0, 10, 0x80), 56, -1), req(4, 0, 10, 0x80));
    eq("epp out of range", flmh_hwp_rescale(req(4, 45, 45, 0x80), 36, 300), req(4, 45, 45, 0x80));
    // upper bits (activity window, bits 32..41/43) survive
    const uint64_t hi = 0x3FFULL << 32;
    eq("upper bits kept", flmh_hwp_rescale(req(4, 45, 45, 0x80) | hi, 56, -1), req(4, 56, 56, 0x80) | hi);
    // package control, the FLMH case: per-core req 0x3000040080062d04 (EPP/desired valid), pkg 0x80192d04 (max 45 des 25)
    const uint64_t creq = 0x3000040080062d04ULL, cpkg = 0x80192d04ULL;
    // P-core highest 57: max 57 + valid, desired 6 (valid, per-core) -> 8 (6*57/45 = 7.6)
    eq("pkg pcore", flmh_hwp_rescale_any(creq, cpkg, 57, -1),
       (creq & ~0xFFFF00ULL) | (57ULL << 8) | (8ULL << 16) | FLMH_HWP_VALID_MAX | FLMH_HWP_VALID_DES);
    // desired not valid per-core: taken from the package (25 -> 32) and marked valid
    const uint64_t creq2 = 0x40080192d04ULL;   // bit 42, no valid bits
    eq("pkg pcore des from pkg", flmh_hwp_rescale_any(creq2, cpkg, 57, -1),
       (creq2 & ~0xFFFF00ULL) | (57ULL << 8) | (32ULL << 16) | FLMH_HWP_VALID_MAX | FLMH_HWP_VALID_DES);
    // E-core highest 36 under package control: untouched
    eq("pkg ecore", flmh_hwp_rescale_any(creq, cpkg, 36, -1), creq);
    // EPP override under package control sets the EPP valid bit
    eq("pkg ecore epp", flmh_hwp_rescale_any(creq2, cpkg, 36, 64), (creq2 & ~0xFF000000ULL) | (64ULL << 24) | FLMH_HWP_VALID_EPP);
    // not package-controlled: same as flmh_hwp_rescale
    eq("any = plain", flmh_hwp_rescale_any(req(4, 45, 45, 0x80), cpkg, 56, -1), req(4, 56, 56, 0x80));
    if (fails) return 1;
    printf("PASS: hwp_math (16 cases)\n");
    return 0;
}
