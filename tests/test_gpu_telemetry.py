#!/usr/bin/env python3
"""Offline contract tests for the XeGfx identity and telemetry slice."""
from pathlib import Path
import re
import struct
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / "subsystems/display-kms/patches/slices/54-kernel-gpu-identity-and-telemetry.patch").read_text()


def model(device):
    return "Intel Arc Graphics" if device in {0x7D55, 0x7D51, 0x7DD5, 0x7D45, 0x7D40} else "Intel Xe Graphics"


def uma_mb(max_mem):
    half, cap = max_mem // 2, max_mem * 3 // 4
    return min(max(half // (1024 * 1024), 1536), cap // (1024 * 1024))


def window_busy(prev_wall, prev_rc6, wall, rc6):
    dw = max(wall - prev_wall, 0)
    dr = max(rc6 - prev_rc6, 0) * 1000
    return dw - min(dr, dw), dw


class GpuTelemetry(unittest.TestCase):
    def test_pci_model_mapping(self):
        for device in (0x7D55, 0x7D51, 0x7DD5, 0x7D45, 0x7D40):
            self.assertEqual(model(device), "Intel Arc Graphics")
        self.assertEqual(model(0x1234), "Intel Xe Graphics")
        self.assertIn('OSData::withBytes(model, (unsigned)strlen(model) + 1)', PATCH)
        self.assertIn('if (!gpu->getProperty("model"))', PATCH)

    def test_sseu_core_and_eu_contract(self):
        self.assertIn('intel_sseu_subslice_total(&gt->info.sseu)', PATCH)
        self.assertIn('eus = gt->info.sseu.eu_total', PATCH)
        self.assertIn('gpu-core-count', PATCH)
        self.assertNotRegex(PATCH, r'gpu-core-count.{0,100}(8|128)')

    def test_uma_budget(self):
        self.assertEqual(uma_mb(16 * 1024**3), 8192)
        self.assertEqual(uma_mb(32 * 1024**3), 16384)
        self.assertGreaterEqual(uma_mb(2 * 1024**3), 1536)
        self.assertIn('bytes * 3 / 4', PATCH)
        self.assertIn('VRAM,totalMB', PATCH)

    def test_rc6_window_monotonic_and_overflow_safe(self):
        busy, total = window_busy(100, 10, 200, 10)
        self.assertEqual((busy, total), (100, 100))
        busy, total = window_busy(200, 10, 100, 20)
        self.assertEqual((busy, total), (0, 0))
        busy, total = window_busy(100, 2**64 - 2, 200, 0)
        self.assertEqual((busy, total), (100, 100))
        self.assertIn('if (dr > dw) dr = dw', PATCH)
        self.assertIn('t.rc6_us >= fPrevRC6', PATCH)
        self.assertIn('fBusy += db;', PATCH)

    def test_runtime_pm_wakeref_contract_and_ref_balance(self):
        self.assertIn('intel_runtime_pm_get_if_in_use(&i915->runtime_pm)', PATCH)
        self.assertIn('intel_runtime_pm_put(&i915->runtime_pm, wakeref)', PATCH)
        self.assertIn('!i915->drm.dev', PATCH)
        self.assertNotRegex(PATCH, r'out->gt_act_mhz = .*\n\+.*pci_get_powerstate')
        snapshot = PATCH.split('+int\n+xg_i915_gpu_telemetry_snapshot', 1)[1].split('\ndiff --git', 1)[0]
        self.assertEqual(snapshot.count('i915 = xg_i915_find(&pdev);'), 1)
        self.assertEqual(snapshot.count('pci_dev_put(pdev);'), 3)
        self.assertIn('if (pdev) pci_dev_put(pdev);', PATCH)

    def test_stats_lock_and_u128_utilization(self):
        self.assertIn('IOLockTryLock(fStatsLock)', PATCH)
        self.assertIn('IOLockUnlock(fStatsLock)', PATCH)
        self.assertIn('(__uint128_t)db * 100ULL', PATCH)
        huge_busy = (2**64 - 1) // 2
        total = 2**64 - 1
        scaled = (huge_busy * 100) // total
        self.assertEqual(min(scaled, 100), 49)
        self.assertNotIn('OSDefineMetaClassAndStructors(IOAccelStatistics2', PATCH)
        self.assertIn('IOAccelStatistics2::init(accel)', PATCH)
        self.assertNotIn('IOAccelStatistics2::init(nullptr)', PATCH)

    def test_kapi_version_size_and_throttle(self):
        self.assertIn('#define XG_GPU_TELEMETRY_VERSION 1u', PATCH)
        self.assertIsNotNone(re.search(r'struct xg_gpu_telemetry \{.*?uint64_t rc6_us, mc6_us, wall_ns;', PATCH, re.S))
        self.assertIn('out->size < sizeof(*out)', PATCH)
        self.assertIn('now - xg_gpu_telemetry_sample_ns < 20000000ULL', PATCH)
        self.assertIn('pci_get_powerstate(pdev->dev.bsddev) != 0', PATCH)
        self.assertIn('if (!gTelemetryReady) return -EAGAIN;', PATCH)
        probe_hunk = PATCH.split('xg_probe(void)', 1)[1].split('xg_gt_check(void)', 1)[0]
        self.assertNotIn('xg_gpu_telemetry_kapi_snapshot', probe_hunk)
        self.assertNotIn('xg_i915_gpu_telemetry_snapshot', probe_hunk)
        self.assertNotIn('XeGfxTelemetryKapi', probe_hunk)

    def test_statistics_abi_and_vtable(self):
        self.assertIn('static_assert(sizeof(IOAccelStatistics2) == 0x68', PATCH)
        header = PATCH.split('+++ b/kexts/NVRM/accel/iofam/IOAccelStatistics2.h\n', 1)[1]
        self.assertEqual(len(re.findall(r'virtual (?:bool|void|IOReturn) ', header)), 13)
        for slot in range(6):
            self.assertIn(f'_RESERVEDIOAccelStatistics{slot}', header)
        self.assertIn('OSObject *newStatistics()', PATCH)
        self.assertIn('addChannel("Overall GPU Busy", 0xfa0ULL)', PATCH)
        self.assertIn('setChannelValue(0xfa1ULL, fTime)', PATCH)


if __name__ == '__main__':
    unittest.main()
