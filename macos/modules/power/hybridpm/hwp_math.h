// SPDX-License-Identifier: BSD-2-Clause
// Pure HWP request arithmetic shared by FLMHHybridPM.kext and its host test (no kernel headers).
#ifndef FLMH_HWP_MATH_H
#define FLMH_HWP_MATH_H
#include <stdint.h>

#define FLMH_HWP_PKG_CONTROL (1ULL << 42)

// XCPM writes IA32_HWP_REQUEST (0x774) with max/desired in 100 MHz ratio units (max = TURBO_RATIO_LIMIT, 45 on a
// Core Ultra 5 125H).  Hybrid P-cores count HWP performance in smaller units (Meteor Lake: 80 MHz, so their
// IA32_HWP_CAPABILITIES highest is ~56 for 4.5 GHz), which turns "4.5 GHz" into ~3.6 GHz.  This maps the request
// onto the core's own scale: max -> highest, desired scaled by the same factor.  Cores whose highest does not exceed
// the requested max (E-cores, 100 MHz units) are left alone, as are package-controlled requests.  epp in 0..255
// replaces the energy-performance preference, anything else keeps XCPM's.
static inline uint64_t flmh_hwp_rescale(uint64_t req, uint32_t highest, int epp)
{
    uint64_t nv = req;
    if (req & FLMH_HWP_PKG_CONTROL) return req;
    const uint32_t max = (uint32_t)(req >> 8) & 0xff, des = (uint32_t)(req >> 16) & 0xff;
    if (max != 0 && highest > max && highest < 0xff) {
        uint32_t d = des ? (des * highest + max / 2) / max : 0;
        if (d > highest) d = highest;
        nv = (nv & ~0xFFFF00ULL) | ((uint64_t)highest << 8) | ((uint64_t)d << 16);
    }
    if (epp >= 0 && epp <= 255) nv = (nv & ~0xFF000000ULL) | ((uint64_t)epp << 24);
    return nv;
}
#endif
