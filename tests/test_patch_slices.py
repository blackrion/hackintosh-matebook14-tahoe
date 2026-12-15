#!/usr/bin/env python3
"""Check topic order, routed paths and kernel contracts without upstream checkouts."""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

if __package__:
    from ._paths import REPO
else:
    from _paths import REPO

import stack_build as stack
import upstream_canary as canary

SLICES = Path("subsystems/display-kms/patches/slices")
ROUTES = {
    "kms_core": (stack.CORE_INCLUDES, [1, 2, 3, 4, 5, 14, 15, 16]),
    "kms_drm": (stack.DRM_INCLUDES, [3]),
    "kms_plugin": (stack.PLUGIN_INCLUDES, [1, 6, 7, 8, 9, 10, 11, 12, 13, 17, 18, 19]),
}


def additions(name, directory=SLICES):
    text = (REPO / directory / name).read_text()
    return "\n".join(line[1:] for line in text.splitlines()
                     if line.startswith("+") and not line.startswith("+++ "))


class PatchSlices(unittest.TestCase):
    def test_order_and_routing(self):
        manifest = stack.load_manifest()
        files = sorted(p.relative_to(REPO) for p in (REPO / SLICES).glob("*.patch"))
        self.assertEqual([int(p.name[:2]) for p in files], list(range(1, 20)))
        docs = (REPO / SLICES.parent / "README.md").read_text()
        targets = {t["groups"][0]: t for t in canary.TARGETS}
        for group, (includes, numbers) in ROUTES.items():
            self.assertEqual(list(includes), targets[group]["includes"])
            routed = [Path(p) for p in manifest["patches"][group] if Path(p).parent == SLICES]
            self.assertEqual(routed, [files[n - 1] for n in numbers])
        for path in files:
            with self.subTest(slice=path.name):
                self.assertIn(f"| `{path.stem}` |", docs)
                stats = subprocess.check_output(["git", "apply", "--numstat", "--", str(path)],
                                                cwd=REPO, text=True)
                actual = set()
                for line in stats.splitlines():
                    name = line.split("\t")[-1]
                    owners = [group for group, (patterns, _) in ROUTES.items()
                              if any(fnmatchcase(name, pattern) for pattern in patterns)]
                    self.assertEqual(len(owners), 1, name)
                    actual.update(owners)
                expected = {g for g, paths in manifest["patches"].items() if str(path) in paths}
                self.assertEqual(actual, expected)
                if int(path.name[:2]) > 10:
                    self.assertNotRegex(additions(path.name), r"/(?:private/)?tmp/|/LaunchDaemons/|/\.xemtl-")

    def test_vblank_wake_all(self):
        path = SLICES.parent / "kernel/xegfx-drm-vblank-wake-all.patch"
        self.assertIn(str(path), stack.load_manifest()["patches"]["kms_drm"])
        stats = subprocess.check_output(["git", "apply", "--numstat", "--", str(path)], cwd=REPO, text=True)
        self.assertIn("drivers/gpu/drm/drm_vblank.c", stats)
        self.assertIn("wake_up_all(&vblank->queue);", additions(path.name, path.parent))

    def test_suspend_failure_reopens_gate(self):
        power = additions("04-s0ix-power.patch")
        before, after = power.split("int rc = xg_i915_pm_suspend(&gPmLastTrace);", 1)
        restore = r"\s*\{\s*xg_sleep_gate_open\(\);\s*gPmState = 1;"
        self.assertRegex(before, r"if \(gPmLastActiveRem > 0\)" + restore +
                         r"[^{}]*return kIOPMAckImplied;\s*\}")
        self.assertRegex(after, r"^\s*if \(rc != 0\)" + restore)

    def test_sleep_gate_provider(self):
        power = additions("04-s0ix-power.patch")
        enter = power.split("xg_sleep_gate_enter(void)", 1)[1].split("\n}", 1)[0]
        leave = power.split("xg_sleep_gate_leave(void)", 1)[1].split("\n}", 1)[0]
        bypass = r"if \(!gPmEnabled \|\| gSleepGateLock == nullptr\)\s*"
        self.assertRegex(enter, bypass + r"return true;")
        self.assertRegex(leave, bypass + r"return;")
        self.assertRegex(enter, r"while \(\(s & kSleepGateClosedBit\) == 0\) \{\s*"
                         r"if \(__atomic_compare_exchange_n\(&gSleepGateState, &s, s \+ 1,[^\n]+\)\)\s*"
                         r"return true;\s*\}\s*return false;")
        self.assertIn("prev = __atomic_fetch_sub(&gSleepGateState, 1,", leave)
        self.assertIn("if ((prev & kSleepGateClosedBit) != 0 && ((prev - 1) & kSleepGateCountMask) == 0)", leave)
        self.assertIn("IOLockWakeup(gSleepGateLock, (void *)&gSleepGateState, false);", leave)

        patch = (REPO / SLICES / "04-s0ix-power.patch").read_text()
        dispatch = " ".join(line[1:].strip() for hunk in patch.split("\n@@ ")
                            if "XeGfxResident::callPlatformFunction" in hunk.splitlines()[0]
                            for line in hunk.splitlines() if line.startswith("+"))
        self.assertIn('if (name && name->isEqualTo("xgSleepGateEnter")) '
                      'return xg_sleep_gate_enter() ? kIOReturnSuccess : kIOReturnNotReady;', dispatch)
        self.assertIn('if (name && name->isEqualTo("xgSleepGateLeave")) { '
                      'xg_sleep_gate_leave(); return kIOReturnSuccess; }', dispatch)

    def test_agdc_drain_keeps_lock_and_calls(self):
        handoff = additions("03-boot-display-handoff.patch")
        self.assertIn("nvdaAgdcDrain();", handoff)
        drain = handoff.split("static void nvdaAgdcDrain(void)", 1)[1].split("IOLockUnlock(gAgdcLock);", 1)[0]
        for call in ("gAgdcCall", "gAgdcAutoCall"):
            self.assertRegex(handoff, rf"if \(!{call}\)\s*{call} = thread_call_allocate")
            self.assertIn(f"thread_call_cancel({call})", drain)
            self.assertNotRegex(handoff, rf"thread_call_free\s*\(\s*{call}\s*\)|{call}\s*=\s*(?:nullptr|NULL|0);")
        self.assertRegex(drain, r"while \(gAgdcRunning \|\| gAgdcTimerArmed\)\s*"
                         r"IOLockSleep\(gAgdcLock, &gAgdcRunning, THREAD_UNINT\);")
        self.assertNotRegex(handoff, r"IOLockFree\s*\(\s*gAgdcLock\s*\)")

    def test_flip_arm_holds_sleep_gate(self):
        patch = (REPO / SLICES / "14-kernel-flip-timeout.patch").read_text()
        hunk = patch.split(" static bool nvAccelXeFlipArm(", 1)[1].split("\n@@", 1)[0]
        arm = " ".join(line[1:].strip() for line in hunk.splitlines() if line.startswith("+"))
        self.assertNotIn("xgSleepGateStatus", arm)
        admission, guard = arm.split("struct SleepGateGuard {", 1)
        self.assertIn('leave = OSSymbol::withCStringNoCopy("xgSleepGateLeave"); '
                      'if (!resident || !leave || nvAccelResidentCall("xgSleepGateEnter", '
                      'nullptr, nullptr, nullptr, nullptr) != kIOReturnSuccess) { '
                      'if (leave) leave->release(); if (kept) *kept = true; return false; }', admission)
        self.assertIn('~SleepGateGuard() { service->callPlatformFunction(symbol, false, '
                      'nullptr, nullptr, nullptr, nullptr); symbol->release(); } '
                      '} sleepGate = { resident, leave }; if (kept) *kept = false;', guard)
        # A nested scope would release the gate before the rest of the flip.
        self.assertEqual(admission.count("{"), 1)  # Only the rejection branch.
        self.assertTrue(admission.endswith("return false; } "))
        self.assertEqual(arm.count('"xgSleepGateEnter"'), 1)
        self.assertEqual(arm.count("callPlatformFunction(symbol,"), 1)

    def test_offline_canary_fails_closed(self):
        target = canary.load_targets(stack.load_manifest())[0]
        with tempfile.TemporaryDirectory() as td, mock.patch.object(canary, "_run") as remote:
            root = Path(td)
            with mock.patch.object(canary, "export_pin", side_effect=ValueError("missing pin")) as export:
                result = canary.run_target(target, root, REPO, pins=root / "pins")
                export.assert_called_once_with(root / "pins", "wtl_nvidia_gfx_core",
                                               target["rev"], root / target["name"])
            self.assertEqual(result["error"], "missing pin")
            self.assertFalse(result["patches"])
            remote.assert_not_called()

    def test_flip_claim_precedes_colour(self):
        flip = additions("14-kernel-flip-timeout.patch")
        claim = flip[flip.index("struct ArmGuard"):flip.index("nvIopColourApply();")]
        self.assertRegex(claim, r"(?s)~ArmGuard.*?gXeFlipArmingEpoch == owner.*?gXeFlipArmingEpoch = 0;")
        self.assertRegex(claim, r"(?s)if \(epoch\).*?IOLockLock\(gXeFlipLock\).*?"
                               r"!gXeFlipArmingEpoch && epoch == __atomic_load_n\(&gXeFlipEpoch.*?"
                               r"armGuard.owner = gXeFlipArmingEpoch = epoch;.*?IOLockUnlock\(gXeFlipLock\).*?"
                               r"if \(!armGuard.owner\).*?return false;")
        for counter in ("failed_keeps", "timeout_keeps"):
            self.assertIn("xegfxaccel_iop_xe_" + counter, flip)

    def test_fence_failure_before_publication(self):
        rw = additions("15-kernel-rw-fence.patch")
        self.assertIn("return !known || (flags & (EXEC_OBJECT_WRITE | EXEC_OBJECT_ASYNC));", rw)
        self.assertIn("unsigned int surf_flags = flags;", rw)
        self.assertIn("surf_flags |= ev->exec->flags & EXEC_OBJECT_ASYNC;", rw)
        self.assertIn("xg_surf_write(ev->exec != NULL, surf_flags)", rw)
        self.assertIn("kvmalloc(count * size, GFP_NOWAIT", rw)
        self.assertRegex(rw, r"(?s)err = xg_gate\(rq, d.v\[i\]\);\s*if \(err\)\s*goto unlock;.*?"
                            r"xg_rr_account\(t, n, &d, sig, candidates\);.*?"
                            r"s->writer = t\[i\].write \? dma_fence_get\(sig\) : NULL;.*?"
                            r"s->readers = t\[i\].fresh;.*?unlock:\s*mutex_unlock\(&xg_surf_exec_lock\)")

    def test_request_stats(self):
        stats = additions("16-kernel-rq-stats.patch")
        self.assertIn("xg_rq_guc_active(rq, priority, rq->guc_prio);", stats)
        self.assertIn("xegfx_rq_totals, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED", stats)
        self.assertIn('"throttle_wait", "throttle_poll", "fence_setup"', stats)


if __name__ == "__main__":
    unittest.main()
